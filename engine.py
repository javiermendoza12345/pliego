"""PDF operations. Every operation has the signature op(files, opts, out) -> list[Path].

`files` is a list of (path, display_name). Runs inside worker processes because
MuPDF is not thread-safe.
"""
import base64
import difflib
import hashlib
import html
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pikepdf
import pymupdf

DATA = Path(os.environ.get("PLIEGO_DATA") or Path(__file__).parent / "data")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif"}


class UserError(Exception):
    """An error whose message is safe and useful to show to the user."""


# ---------- helpers ----------

_status = {"file": None, "prefix": ""}


def progress(text):
    """Tell the interface what the current job is doing."""
    if _status["file"]:
        try:
            _status["file"].write_text(_status["prefix"] + text, encoding="utf-8")
        except OSError:
            pass  # The server may be reading it; the next update will get through.


def note(out, text):
    with open(out / "_note.txt", "a", encoding="utf-8") as f:
        f.write(text)


def download(url, dest, label, digest=None):
    """Download once, resuming partial files and checking the SHA-256 when known."""
    if dest.exists():
        return dest
    import httpx
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    try:
        have = part.stat().st_size if part.exists() else 0
        with httpx.stream("GET", url, timeout=60, follow_redirects=True,
                          headers={"Range": f"bytes={have}-"} if have else {}) as r:
            if r.status_code != 416:  # 416: the partial file was already complete.
                r.raise_for_status()
                if r.status_code != 206:
                    have = 0
                total, shown = have + int(r.headers.get("content-length", 0)), -1
                if shutil.disk_usage(dest.parent).free < total - have + 500 * 1024 ** 2:
                    raise UserError("No hay espacio suficiente en el disco para la descarga.")
                with open(part, "ab" if have else "wb") as f:
                    for chunk in r.iter_bytes(1024 * 256):
                        f.write(chunk)
                        have += len(chunk)
                        if total and have * 100 // total != shown:
                            shown = have * 100 // total
                            progress(f"{label}: {shown} %")
    except httpx.HTTPError as e:
        raise UserError("La descarga falló. Revisa tu conexión y repite: continuará donde se quedó.") from e
    if digest:
        with open(part, "rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                f.close()
                part.unlink()
                raise UserError("La descarga llegó dañada. Vuelve a intentarlo.")
    part.replace(dest)
    return dest


def open_pdf(path):
    try:
        doc = pymupdf.open(path)
    except Exception as e:
        raise UserError("No se pudo abrir el PDF. Prueba antes con «Reparar».") from e
    if doc.needs_pass:
        raise UserError("El PDF tiene contraseña. Quítala antes con «Desbloquear».")
    if not doc.is_pdf:
        raise UserError("El archivo no es un PDF.")
    return doc


def target(out, name, suffix="", ext=".pdf"):
    """Return a non-colliding output path derived from the original name."""
    stem = Path(name).stem + suffix
    path, n = out / (stem + ext), 2
    while path.exists():
        path, n = out / f"{stem} ({n}){ext}", n + 1
    return path


def save(doc, path):
    doc.save(path, garbage=3, deflate=True)
    doc.close()
    return path


def parse_pages(spec, total):
    """Parse '1-3, 5, 8-' into zero-based indexes. Empty means all pages."""
    spec = (spec or "").replace(" ", "")
    if not spec:
        return list(range(total))
    result = []
    for part in spec.split(","):
        m = re.fullmatch(r"(\d*)(-?)(\d*)", part)
        if not part or not m or not (m[1] or m[3]):
            raise UserError(f"Rango de páginas no válido: «{part}». Ejemplo: 1-3,5,8-")
        a = int(m[1] or 1)
        b = int(m[3] or total) if m[2] else a
        if not 1 <= a <= total or not 1 <= b <= total:
            raise UserError(f"«{part}» se sale del documento, que tiene {total} páginas.")
        result += range(a - 1, b) if a <= b else range(a - 1, b - 2, -1)
    return result


def number(value, low, high, label):
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise UserError(f"{label}: escribe un número.") from None
    if not low <= value <= high:
        raise UserError(f"{label}: debe estar entre {low:g} y {high:g}.")
    return value


def rgb(value):
    m = re.fullmatch(r"#([0-9a-fA-F]{6})", value or "")
    return tuple(int(m[1][i:i + 2], 16) / 255 for i in (0, 2, 4)) if m else (0, 0, 0)


def is_latin(text):
    try:
        text.encode("latin-1")
        return True
    except UnicodeEncodeError:
        return False


def invisible_text(page, words):
    """Add a searchable, invisible text layer. words = [(rect, text)]."""
    for rect, text in words:
        rect = pymupdf.Rect(rect)
        if not text.strip() or rect.is_empty:
            continue
        font = "helv" if is_latin(text) else "china-s"
        unit = pymupdf.get_text_length(text, fontname=font, fontsize=1)
        if unit <= 0:
            continue
        size = max(1, rect.height * 0.8)
        origin = pymupdf.Point(rect.x0, rect.y1 - rect.height * 0.2)
        stretch = pymupdf.Matrix(rect.width / (unit * size), 1)
        page.insert_text(origin, text, fontsize=size, fontname=font,
                         render_mode=3, morph=(origin, stretch))


def each(files, out, suffix, change):
    """Apply an in-place change to every PDF."""
    result = []
    for path, name in files:
        doc = open_pdf(path)
        doc = change(doc) or doc
        result.append(save(doc, target(out, name, suffix)))
    return result


# ---------- organise ----------

def merge(files, o, out):
    if len(files) < 2:
        raise UserError("Añade al menos dos PDF para unirlos.")
    doc, toc = pymupdf.open(), []
    for path, name in files:
        src = open_pdf(path)
        start = doc.page_count
        toc.append([1, Path(name).stem, start + 1])
        toc += [[lvl + 1, title, page + start] for lvl, title, page in src.get_toc() if page > 0]
        doc.insert_pdf(src)
    if o.get("bookmarks", True):
        doc.set_toc(toc)
    return [save(doc, target(out, "unido.pdf"))]


def split(files, o, out):
    result, mode = [], o.get("mode", "ranges")
    for path, name in files:
        doc = open_pdf(path)
        total = doc.page_count
        if mode == "ranges":
            groups = [parse_pages(p, total) for p in (o.get("ranges") or "").split(",") if p.strip()]
            if not groups:
                raise UserError("Escribe los rangos, por ejemplo: 1-3,4-6")
        elif mode == "every":
            n = int(number(o.get("every"), 1, 10000, "Páginas por archivo"))
            groups = [list(range(i, min(i + n, total))) for i in range(0, total, n)]
        elif mode == "bookmarks":
            starts = sorted({0} | {p - 1 for lvl, _, p in doc.get_toc() if lvl == 1 and p > 0})
            if len(starts) < 2:
                raise UserError("El PDF no tiene marcadores suficientes para dividirlo.")
            groups = [list(range(a, b)) for a, b in zip(starts, starts[1:] + [total])]
        else:
            limit = number(o.get("size"), 0.05, 10000, "Tamaño máximo") * 1024 * 1024
            groups, used = [], 0
            for i in range(total):
                one = pymupdf.open()
                one.insert_pdf(doc, from_page=i, to_page=i)
                weight = len(one.tobytes(garbage=3, deflate=True))
                if not groups or used + weight > limit:
                    groups.append([])
                    used = 0
                groups[-1].append(i)
                used += weight
        for pages in groups:
            part = pymupdf.open(path)
            part.select(pages)
            label = f"_{pages[0] + 1}" + (f"-{pages[-1] + 1}" if len(pages) > 1 else "")
            result.append(save(part, target(out, name, label)))
    return result


def extract_pages(files, o, out):
    if not (o.get("pages") or "").strip():
        raise UserError("Indica qué páginas quieres extraer.")
    return each(files, out, "_extraido", lambda d: d.select(parse_pages(o["pages"], d.page_count)))


def remove_pages(files, o, out):
    if not (o.get("pages") or "").strip():
        raise UserError("Indica qué páginas quieres quitar.")

    def change(doc):
        drop = set(parse_pages(o["pages"], doc.page_count))
        keep = [i for i in range(doc.page_count) if i not in drop]
        if not keep:
            raise UserError("No puedes quitar todas las páginas.")
        doc.select(keep)
    return each(files, out, "_recortado", change)


def organize(files, o, out):
    plan = o.get("plan") or []
    if not plan:
        raise UserError("El documento quedaría vacío.")
    sources, doc = [open_pdf(p) for p, _ in files], pymupdf.open()
    for step in plan:
        if step.get("blank"):
            size = doc[-1].rect if doc.page_count else pymupdf.paper_rect("a4")
            doc.new_page(width=size.width, height=size.height)
            continue
        src, pno = sources[int(step["f"])], int(step["p"])
        doc.insert_pdf(src, from_page=pno, to_page=pno)
        page = doc[-1]
        page.set_rotation((page.rotation + int(step.get("rot", 0))) % 360)
    return [save(doc, target(out, files[0][1], "_organizado"))]


def rotate(files, o, out):
    def change(doc):
        for i in parse_pages(o.get("pages"), doc.page_count):
            doc[i].set_rotation((doc[i].rotation + int(o.get("angle", 90))) % 360)
    return each(files, out, "_girado", change)


def bookmarks(files, o, out):
    rows = o.get("rows")
    if rows is None:
        raise UserError("Espera a que se cargue el índice del documento.")

    def change(doc):
        old, toc = doc.get_toc(simple=False), []
        for i, r in enumerate(rows, 1):
            title = re.sub(r"\s+", " ", str(r.get("title", ""))).strip()[:300]
            if not title:
                raise UserError(f"El marcador {i} no tiene título.")
            page = int(number(r.get("page"), 1, doc.page_count, f"Página de «{title}»"))
            # The first level is 1 and a child can only be one level deeper than its parent.
            level = max(1, min(int(r.get("level", 1)), toc[-1][0] + 1 if toc else 1))
            src = r.get("src")
            exact = old[src] if isinstance(src, int) and 0 <= src < len(old) else None
            # Untouched destinations keep their exact position inside the page.
            toc.append([level, title, page] + ([exact[3]] if exact and exact[2] == page else []))
        doc.set_toc(toc)
    return each(files[:1], out, "_marcadores", change)


# ---------- optimise ----------

LEVELS = {"low": (200, 85), "medium": (144, 70), "high": (96, 45)}
# From gentle to strong, used when the user asks for a maximum size.
LADDER = [(220, 88), (200, 82), (170, 75), (144, 68), (120, 58), (96, 45), (72, 35), (50, 25)]


def shrink(path, dest, dpi, quality, gray):
    doc = open_pdf(path)
    doc.rewrite_images(dpi_threshold=dpi + 10, dpi_target=dpi, quality=quality, set_to_gray=gray)
    try:
        doc.subset_fonts()
    except Exception:
        pass  # Some fonts cannot be subset; the file is still valid.
    doc.save(dest, garbage=4, deflate=True, use_objstms=1)
    doc.close()
    if dest.stat().st_size >= path.stat().st_size and not gray:
        shutil.copyfile(path, dest)  # Already optimal: never return a bigger file.
    return dest.stat().st_size


def compress(files, o, out):
    result, gray = [], bool(o.get("gray"))
    for path, name in files:
        dest = target(out, name, "_comprimido")
        if o.get("level") != "target":
            shrink(path, dest, *LEVELS[o.get("level", "medium")], gray)
        else:
            limit = number(o.get("target"), 0.01, 10000, "Tamaño máximo") * 1024 * 1024
            if path.stat().st_size <= limit and not gray:
                open_pdf(path).close()
                shutil.copyfile(path, dest)
            else:
                compress_to(path, dest, limit, gray)
                if dest.stat().st_size > limit:
                    note(out, f"«{name}» no baja de {dest.stat().st_size / 1048576:.2f} MB sin perder texto. "
                              "Prueba a dividirlo o a pasarlo a escala de grises.\n")
        result.append(dest)
    return result


def compress_to(path, dest, limit, gray):
    """Find the gentlest compression that fits, trying about three of the eight steps."""
    low, high, best = 0, len(LADDER) - 1, None
    trial = dest.with_suffix(".trial")
    while low <= high:
        mid = (low + high) // 2
        progress(f"Buscando la mejor calidad que quepa, intento con {LADDER[mid][0]} ppp")
        size = shrink(path, trial, *LADDER[mid], gray)
        if size <= limit:
            best, high = size, mid - 1
            trial.replace(dest)
        else:
            low = mid + 1
            if best is None:
                trial.replace(dest)  # Keep the strongest attempt in case nothing fits.
    trial.unlink(missing_ok=True)


# ---------- hidden data ----------

def plain_jpeg(data):
    """Drop EXIF, XMP, IPTC and comments from a JPEG without touching its pixels."""
    if data[:2] != b"\xff\xd8":
        return data
    kept, i = [data[:2]], 2
    while i + 4 <= len(data) and data[i] == 0xFF and data[i + 1] != 0xDA:
        end = i + 2 + int.from_bytes(data[i + 2:i + 4], "big")
        if data[i + 1] not in (0xE1, 0xED, 0xFE):
            kept.append(data[i:end])
        i = end
    return b"".join(kept) + data[i:]


def clean_hidden(files, o, out):
    result, name_of = [], pikepdf.Name
    for path, name in files:
        open_pdf(path).close()
        counts = Counter()
        with pikepdf.open(path) as pdf:
            root = pdf.Root
            names = root.get("/Names", {})
            if o.get("metadata", True):
                counts["datos del documento"] = len(pdf.docinfo) + ("/Metadata" in root)
                del pdf.docinfo
                for key in ("/ID",):
                    if key in pdf.trailer:
                        del pdf.trailer[key]
                for obj in pdf.objects:
                    if not isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream)):
                        continue
                    for key in ("/Metadata", "/PieceInfo", "/LastModified"):
                        if key in obj:
                            del obj[key]
                    if isinstance(obj, pikepdf.Stream) and obj.get("/Filter") == name_of.DCTDecode:
                        raw = obj.read_raw_bytes()
                        plain = plain_jpeg(raw)
                        if len(plain) < len(raw):
                            obj.write(plain, filter=name_of.DCTDecode, decode_parms=obj.get("/DecodeParms"))
                            counts["fotos con datos ocultos"] += 1
            if o.get("attachments", True):
                if "/EmbeddedFiles" in names:
                    counts["archivos adjuntos"] += len(pdf.attachments)
                    del names["/EmbeddedFiles"]
                for holder in [root, *(p.obj for p in pdf.pages)]:
                    if "/AF" in holder:
                        del holder["/AF"]
            if o.get("scripts", True):
                if "/JavaScript" in names:
                    counts["programas incrustados"] += 1
                    del names["/JavaScript"]
                action = root.get("/OpenAction")
                if isinstance(action, pikepdf.Dictionary) and action.get("/S") != name_of.GoTo:
                    counts["programas incrustados"] += 1
                    del root["/OpenAction"]
                for holder in [root, *(p.obj for p in pdf.pages)]:
                    if "/AA" in holder:
                        counts["programas incrustados"] += 1
                        del holder["/AA"]
            for page in pdf.pages:
                if "/Thumb" in page:
                    del page["/Thumb"]
                kept = []
                for a in page.get("/Annots", []):
                    kind = a.get("/Subtype")
                    if kind == name_of.FileAttachment and o.get("attachments", True):
                        counts["archivos adjuntos"] += 1
                        continue
                    if kind not in (name_of.Link, name_of.Widget) and o.get("comments", True):
                        counts["comentarios y notas"] += kind != name_of.Popup
                        continue
                    if kind not in (name_of.Link, name_of.Widget) and o.get("metadata", True):
                        for key in ("/T", "/M", "/CreationDate"):
                            if key in a:
                                del a[key]
                    kept.append(a)
                if "/Annots" in page and len(kept) < len(page.Annots):
                    page.Annots = pdf.make_indirect(pikepdf.Array(kept))
            dest = target(out, name, "_limpio")
            pdf.save(dest)
        found = ", ".join(f"{n} {label}" for label, n in counts.items() if n)
        note(out, f"«{name}»: " + (f"se quitó {found}.\n" if found else "no tenía datos ocultos de los elegidos.\n"))
        result.append(dest)
    return result


def repair(files, o, out):
    result = []
    for path, name in files:
        dest = target(out, name, "_reparado")
        try:
            doc = pymupdf.open(path, filetype="pdf")
            if doc.needs_pass:
                raise UserError("El PDF tiene contraseña. Desbloquéalo primero.")
            if not doc.page_count:
                raise ValueError("no pages")
            save(doc, dest)
        except UserError:
            raise
        except Exception:
            try:
                with pikepdf.open(path) as pdf:
                    if not len(pdf.pages):
                        raise ValueError("no pages")
                    pdf.save(dest)
            except Exception as e:
                raise UserError(f"«{name}» está demasiado dañado para recuperarlo.") from e
        result.append(dest)
    return result


_ocr = None


def ocr_engine():
    global _ocr
    if _ocr is None:
        from rapidocr import RapidOCR
        _ocr = RapidOCR()
    return _ocr


def ocr_page(page, dpi=200):
    """Return [(rect in unrotated page space, text)] recognised on the page."""
    import numpy as np
    pix = page.get_pixmap(dpi=dpi)
    img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, 2::-1]
    res = ocr_engine()(np.ascontiguousarray(img))
    if res.boxes is None:
        return []
    k = 72 / dpi
    return [(pymupdf.Rect(b[:, 0].min() * k, b[:, 1].min() * k, b[:, 0].max() * k, b[:, 1].max() * k), t)
            for b, t in zip(np.asarray(res.boxes), res.txts)]


def ocr(files, o, out):
    result = []
    for path, name in files:
        doc, lines = open_pdf(path), []
        for page in doc:
            progress(f"Página {page.number + 1} de {doc.page_count}")
            if page.get_text().strip() and not o.get("force"):
                lines.append(page.get_text())
                continue
            if page.rotation:
                page.remove_rotation()
            found = ocr_page(page)
            invisible_text(page, found)
            lines.append("\n".join(t for _, t in found))
        result.append(save(doc, target(out, name, "_ocr")))
        if o.get("txt"):
            txt = target(out, name, "_ocr", ".txt")
            txt.write_text("\n\n".join(lines), encoding="utf-8")
            result.append(txt)
    return result


# ---------- convert to PDF ----------

def find_program(names, places):
    for n in names:
        if shutil.which(n):
            return shutil.which(n)
    for base in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        for p in places:
            full = Path(os.environ.get(base, "C:/")) / p
            if full.exists():
                return str(full)
    return None


def soffice():
    return find_program(["soffice"], ["LibreOffice/program/soffice.exe"])


def chromium():
    return find_program(["msedge", "chrome", "chromium"],
                        ["Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe"])


def browser_pdf(url, dest):
    exe = chromium()
    if not exe:
        raise UserError("Hace falta Microsoft Edge o Google Chrome para esta conversión.")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        try:
            subprocess.run([exe, "--headless=new", "--disable-gpu", "--no-first-run", "--disable-extensions",
                            f"--user-data-dir={profile}", "--no-pdf-header-footer",
                            f"--print-to-pdf={dest}", url], timeout=90, capture_output=True,
                           creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise UserError("La página tardó demasiado en responder.") from None
    if not dest.exists():
        raise UserError("No se pudo convertir la página.")
    return dest


def html_pdf(body, dest, css="@page{margin:20mm}"):
    page = ("<!doctype html><meta charset=utf-8><style>body{font:11pt Calibri,'Segoe UI',sans-serif;margin:0}"
            "table{border-collapse:collapse}td,th{border:1px solid #bbb;padding:3px 6px;vertical-align:top}"
            f"img{{max-width:100%}}{css}</style>{body}")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        src = Path(tmp) / "source.html"
        src.write_text(page, encoding="utf-8")
        return browser_pdf(src.as_uri(), dest)


def office_pdf(path, dest, fmt="pdf"):
    """Use LibreOffice when installed. Returns None when it is not available."""
    exe = soffice()
    if not exe:
        return None
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        subprocess.run([exe, f"-env:UserInstallation={(Path(tmp) / 'profile').as_uri()}", "--headless",
                        "--convert-to", fmt, "--outdir", tmp, str(path)], timeout=240, capture_output=True,
                       creationflags=NO_WINDOW)
        made = Path(tmp) / f"{path.stem}.{fmt}"
        if not made.exists():
            raise UserError("LibreOffice no pudo convertir el archivo.")
        shutil.move(made, dest)
    return dest


def fit_width(path, dest):
    """Copy an .xlsx making every sheet one page wide.

    The XML is edited directly because openpyxl would drop charts and images.
    """
    from lxml import etree
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    before_setup = {ns + t for t in (
        "sheetPr dimension sheetViews sheetFormatPr cols sheetData sheetCalcPr sheetProtection protectedRanges "
        "scenarios autoFilter sortState dataConsolidate customSheetViews mergeCells phoneticPr "
        "conditionalFormatting dataValidations hyperlinks printOptions pageMargins").split()}
    try:
        with zipfile.ZipFile(path) as src, zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as out:
            for entry in src.infolist():
                data = src.read(entry)
                if re.fullmatch(r"xl/worksheets/[^/]+\.xml", entry.filename):
                    root = etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True))
                    if root.tag == ns + "worksheet":
                        props = root.find(ns + "sheetPr")
                        if props is None:
                            props = etree.Element(ns + "sheetPr")
                            root.insert(0, props)
                        fit = props.find(ns + "pageSetUpPr")
                        if fit is None:
                            fit = etree.SubElement(props, ns + "pageSetUpPr")
                        fit.set("fitToPage", "1")
                        setup = root.find(ns + "pageSetup")
                        if setup is None:
                            setup = etree.Element(ns + "pageSetup")
                            root.insert(sum(child.tag in before_setup for child in root), setup)
                        setup.set("fitToWidth", "1")
                        setup.set("fitToHeight", "0")  # As many pages tall as needed.
                        breaks = root.find(ns + "colBreaks")
                        if breaks is not None:
                            root.remove(breaks)
                        data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
                out.writestr(entry.filename, data)
    except (zipfile.BadZipFile, etree.XMLSyntaxError, RuntimeError) as e:
        raise UserError("No se pudo leer el archivo de Excel. Puede estar dañado o tener contraseña.") from e
    return dest


def sheet_pdf(path, dest, fit):
    if not fit or not soffice():
        return office_pdf(path, dest)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        source = path
        if path.suffix.lower() != ".xlsx":
            source = office_pdf(path, Path(tmp) / "modern.xlsx", "xlsx")
        return office_pdf(fit_width(source, Path(tmp) / "fitted.xlsx"), dest)


def need_modern(path, ext):
    if path.suffix.lower() != ext:
        raise UserError(f"El formato {path.suffix} necesita LibreOffice. Guárdalo como {ext} o instala LibreOffice.")


def word_to_pdf(files, o, out):
    result = []
    for path, name in files:
        dest = target(out, name)
        if not office_pdf(path, dest):
            need_modern(path, ".docx")
            import mammoth
            with open(path, "rb") as f:
                html_pdf(mammoth.convert_to_html(f).value, dest)
        result.append(dest)
    return result


def excel_to_pdf(files, o, out):
    result = []
    for path, name in files:
        dest = target(out, name)
        if not sheet_pdf(path, dest, o.get("fit", True)):
            need_modern(path, ".xlsx")
            import openpyxl
            book, body = openpyxl.load_workbook(path, data_only=True), []
            for sheet in book.worksheets:
                if sheet.sheet_state != "visible":
                    continue
                spans, hidden = {}, set()
                for r in sheet.merged_cells.ranges:
                    spans[(r.min_row, r.min_col)] = (r.max_row - r.min_row + 1, r.max_col - r.min_col + 1)
                    hidden |= {(a, b) for a in range(r.min_row, r.max_row + 1)
                               for b in range(r.min_col, r.max_col + 1)} - {(r.min_row, r.min_col)}
                rows = []
                for row in sheet.iter_rows():
                    cells = []
                    for c in row:
                        if (c.row, c.column) in hidden:
                            continue
                        style = "font-weight:700;" if c.font and c.font.b else ""
                        fill = c.fill.fgColor.rgb if c.fill and c.fill.fill_type == "solid" else None
                        if isinstance(fill, str) and re.fullmatch(r"[0-9A-Fa-f]{8}", fill):
                            style += f"background:#{fill[2:]};"
                        v = c.value
                        if isinstance(v, (int, float)) and not isinstance(v, bool):
                            style += "text-align:right;"
                            v = f"{v:.0%}" if "%" in c.number_format else (f"{v:,.2f}" if "0.00" in c.number_format else v)
                        elif isinstance(v, datetime):
                            v = v.strftime("%d/%m/%Y")
                        rs, cs = spans.get((c.row, c.column), (1, 1))
                        cells.append(f'<td rowspan={rs} colspan={cs} style="{style}">'
                                     f'{html.escape("" if v is None else str(v))}</td>')
                    rows.append("<tr>" + "".join(cells) + "</tr>")
                body.append(f"<section><h3>{html.escape(sheet.title)}</h3><table>{''.join(rows)}</table></section>")
            html_pdf("".join(body), dest, "@page{size:A4 landscape;margin:12mm}body{font-size:9pt}"
                                          "section+section{break-before:page}")
        result.append(dest)
    return result


def ppt_to_pdf(files, o, out):
    result = []
    for path, name in files:
        dest = target(out, name)
        if not office_pdf(path, dest):
            need_modern(path, ".pptx")
            from pptx import Presentation
            deck = Presentation(path)
            pt = lambda v: (v or 0) / 12700
            w, h = pt(deck.slide_width), pt(deck.slide_height)

            def paragraphs(frame):
                parts = []
                for p in frame.paragraphs:
                    runs = []
                    for r in p.runs:
                        size = r.font.size.pt if r.font.size else 18
                        color = ""
                        try:
                            if r.font.color and r.font.color.rgb:
                                color = f"color:#{r.font.color.rgb};"
                        except AttributeError:
                            pass  # Theme colours have no direct RGB value.
                        weight = "font-weight:700;" if r.font.bold else ""
                        runs.append(f'<span style="font-size:{size}pt;{color}{weight}">{html.escape(r.text)}</span>')
                    align = {2: "center", 3: "right"}.get(int(p.alignment or 1), "left")
                    parts.append(f'<p style="margin:0 0 4pt;text-align:{align}">{"".join(runs) or "&nbsp;"}</p>')
                return "".join(parts)

            def shapes(items):
                for s in items:
                    if s.shape_type == 6:  # Group
                        yield from shapes(s.shapes)
                        continue
                    box = f"left:{pt(s.left)}pt;top:{pt(s.top)}pt;width:{pt(s.width)}pt;height:{pt(s.height)}pt"
                    if hasattr(s, "image"):
                        data = base64.b64encode(s.image.blob).decode()
                        yield f'<img style="{box}" src="data:{s.image.content_type};base64,{data}">'
                    elif getattr(s, "has_table", False) and s.has_table:
                        rows = "".join("<tr>" + "".join(f"<td>{paragraphs(c.text_frame)}</td>" for c in r.cells)
                                       + "</tr>" for r in s.table.rows)
                        yield f'<div style="{box}"><table style="width:100%">{rows}</table></div>'
                    elif s.has_text_frame:
                        yield f'<div style="{box}">{paragraphs(s.text_frame)}</div>'
            body = "".join(f"<section>{''.join(shapes(s.shapes))}</section>" for s in deck.slides)
            html_pdf(body, dest, f"@page{{size:{w}pt {h}pt;margin:0}}section{{position:relative;width:{w}pt;"
                                 f"height:{h - 1}pt;overflow:hidden;break-after:page}}section:last-child"
                                 "{break-after:auto}section>*{position:absolute}")
        result.append(dest)
    return result


def html_to_pdf(files, o, out):
    result, url = [], (o.get("url") or "").strip()
    if url:
        if not re.match(r"https?://[^\s]+$", url):
            raise UserError("La dirección debe empezar por http:// o https://")
        host = re.sub(r"[^\w.-]", "_", url.split("/")[2])
        result.append(browser_pdf(url, target(out, host + ".pdf", ext="")))
    for path, name in files:
        result.append(browser_pdf(path.as_uri(), target(out, name)))
    if not result:
        raise UserError("Añade un archivo HTML o escribe una dirección web.")
    return result


def place_image(doc, data, size, margin):
    pix = pymupdf.Pixmap(data)
    if size == "fit":
        k = 72 / 150
        w, h = pix.width * k + 2 * margin, pix.height * k + 2 * margin
    else:
        w, h = pymupdf.paper_size(size)
        if pix.width > pix.height:
            w, h = h, w
    page = doc.new_page(width=w, height=h)
    page.insert_image(page.rect + (margin, margin, -margin, -margin), stream=data)


def normal_image(path):
    """Apply EXIF orientation and return JPEG or PNG bytes for every frame."""
    from PIL import Image, ImageOps, ImageSequence
    try:
        img = Image.open(path)
        for frame in ImageSequence.Iterator(img):
            f, buf = ImageOps.exif_transpose(frame), io.BytesIO()
            if f.mode in ("RGBA", "LA", "P"):
                f.convert("RGBA").save(buf, "PNG")
            else:
                f.convert("RGB").save(buf, "JPEG", quality=92)
            yield buf.getvalue()
    except OSError as e:
        raise UserError("Una de las imágenes no se puede leer.") from e


def image_to_pdf(files, o, out):
    margin, doc, result = float(o.get("margin", 0)), pymupdf.open(), []
    for path, name in files:
        for data in normal_image(path):
            place_image(doc, data, o.get("size", "a4"), margin)
        if o.get("separate"):
            result.append(save(doc, target(out, name)))
            doc = pymupdf.open()
    return result or [save(doc, target(out, "imagenes.pdf"))]


def scan_to_pdf(files, o, out):
    import cv2
    import numpy as np
    doc = pymupdf.open()
    for path, _ in files:
        for data in normal_image(path):
            img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
            if o.get("crop", True):
                img = flatten_sheet(img)
            look = o.get("look", "color")
            if look != "color":
                img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            if look == "bw":
                img = cv2.adaptiveThreshold(cv2.medianBlur(img, 3), 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                            cv2.THRESH_BINARY, 41, 15)
            ok, buf = cv2.imencode(".png" if look == "bw" else ".jpg", img)
            place_image(doc, buf.tobytes(), "a4", 0)
    if o.get("ocr"):
        for page in doc:
            invisible_text(page, ocr_page(page))
    return [save(doc, target(out, "escaneo.pdf"))]


def flatten_sheet(img):
    """Find the paper sheet in a photo and correct its perspective."""
    import cv2
    import numpy as np
    k = 800 / max(img.shape[:2])
    small = cv2.GaussianBlur(cv2.cvtColor(cv2.resize(img, None, fx=k, fy=k), cv2.COLOR_BGR2GRAY), (5, 5), 0)
    edges = cv2.dilate(cv2.Canny(small, 50, 150), np.ones((3, 3), np.uint8))
    contours = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
    for c in sorted(contours, key=cv2.contourArea, reverse=True)[:5]:
        quad = cv2.approxPolyDP(c, 0.02 * cv2.arcLength(c, True), True)
        if len(quad) == 4 and cv2.contourArea(quad) > small.size * 0.2:
            pts = quad.reshape(4, 2).astype("float32") / k
            total, diff = pts.sum(1), np.diff(pts, axis=1)[:, 0]
            src = np.array([pts[total.argmin()], pts[diff.argmin()], pts[total.argmax()], pts[diff.argmax()]], "float32")
            w = int(max(np.linalg.norm(src[0] - src[1]), np.linalg.norm(src[3] - src[2])))
            h = int(max(np.linalg.norm(src[0] - src[3]), np.linalg.norm(src[1] - src[2])))
            dst = np.array([[0, 0], [w, 0], [w, h], [0, h]], "float32")
            return cv2.warpPerspective(img, cv2.getPerspectiveTransform(src, dst), (w, h))
    return img


# ---------- convert from PDF ----------

def pdf_to_word(files, o, out):
    from pdf2docx import Converter
    result = []
    for path, name in files:
        doc = open_pdf(path)
        if not any(p.get_text().strip() for p in doc):
            raise UserError("El PDF es un escaneo sin texto. Pásalo antes por «Reconocer texto (OCR)».")
        doc.close()
        dest, conv = target(out, name, ext=".docx"), Converter(str(path))
        try:
            conv.convert(str(dest))
        finally:
            conv.close()
        result.append(dest)
    return result


def pdf_to_excel(files, o, out):
    import openpyxl
    from openpyxl.styles import Font
    result = []
    for path, name in files:
        doc, book = open_pdf(path), openpyxl.Workbook()
        book.remove(book.active)

        def value(text):
            text = (text or "").strip()
            if re.fullmatch(r"-?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?", text) and not re.match(r"-?0\d", text) and len(text) < 16:
                return float(text.replace(",", "")) if "." in text else int(text.replace(",", ""))
            return text
        for page in doc:
            tables = page.find_tables().tables
            for n, table in enumerate(tables, 1):
                sheet = book.create_sheet(f"Pág {page.number + 1} tabla {n}")
                for r, row in enumerate(table.extract(), 1):
                    for c, cell in enumerate(row, 1):
                        x = sheet.cell(r, c, value(cell))
                        if isinstance(x.value, str) and x.data_type == "f":
                            x.data_type = "s"  # Never turn PDF text into a live formula.
                        x.font = Font(bold=r == 1)
            if not tables and not o.get("tables_only"):
                rows = {}
                for x0, y0, x1, y1, text, *_ in page.get_text("words"):
                    rows.setdefault(round((y0 + y1) / 8), []).append((x0, x1, text))
                if rows:
                    sheet = book.create_sheet(f"Pág {page.number + 1}")
                    for r, key in enumerate(sorted(rows), 1):
                        cells, last = [], None
                        for x0, x1, text in sorted(rows[key]):
                            if last is not None and x0 - last < 8:
                                cells[-1] += " " + text
                            else:
                                cells.append(text)
                            last = x1
                        for c, cell in enumerate(cells, 1):
                            x = sheet.cell(r, c, value(cell))
                            if x.data_type == "f":
                                x.data_type = "s"
        if not book.worksheets:
            raise UserError("No se encontraron datos. Si es un escaneo, pásalo antes por OCR.")
        dest = target(out, name, ext=".xlsx")
        book.save(dest)
        result.append(dest)
    return result


def pdf_to_ppt(files, o, out):
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.util import Pt
    result = []
    for path, name in files:
        doc, deck = open_pdf(path), Presentation()
        first = doc[0].rect
        deck.slide_width, deck.slide_height = Pt(first.width), Pt(first.height)
        for page in doc:
            if page.rotation:
                page.remove_rotation()
            slide = deck.slides.add_slide(deck.slide_layouts[6])
            k = min(first.width / page.rect.width, first.height / page.rect.height)
            blocks = [b for b in page.get_text("dict")["blocks"] if b["type"] == 0] if o.get("editable", True) else []
            for b in blocks:
                page.add_redact_annot(b["bbox"], fill=False, cross_out=False)
            if blocks:
                page.apply_redactions(images=0, graphics=0)
            slide.shapes.add_picture(io.BytesIO(page.get_pixmap(dpi=150).tobytes("png")), 0, 0,
                                     Pt(page.rect.width * k), Pt(page.rect.height * k))
            for b in blocks:
                x0, y0, x1, y1 = (v * k for v in b["bbox"])
                frame = slide.shapes.add_textbox(Pt(x0), Pt(y0), Pt(x1 - x0 + 6), Pt(y1 - y0)).text_frame
                frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
                frame.word_wrap = False
                for i, line in enumerate(b["lines"]):
                    para = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
                    for s in line["spans"]:
                        run = para.add_run()
                        run.text = re.sub(r"[\x00-\x08\x0b-\x1f]", "", s["text"])
                        run.font.size = Pt(max(1, round(s["size"] * k, 1)))
                        run.font.bold = bool(s["flags"] & 16)
                        run.font.italic = bool(s["flags"] & 2)
                        run.font.color.rgb = RGBColor.from_string(f"{s['color'] & 0xFFFFFF:06X}")
        dest = target(out, name, ext=".pptx")
        deck.save(dest)
        result.append(dest)
    return result


def pdf_to_image(files, o, out):
    result, fmt = [], o.get("format", "jpg")
    for path, name in files:
        doc = open_pdf(path)
        if o.get("mode") == "extract":
            seen = set()
            for page in doc:
                for img in page.get_images(full=True):
                    if img[0] in seen:
                        continue
                    seen.add(img[0])
                    data = doc.extract_image(img[0])
                    if data:
                        dest = target(out, name, f"_imagen{len(seen)}", "." + data["ext"])
                        dest.write_bytes(data["image"])
                        result.append(dest)
            continue
        for i in parse_pages(o.get("pages"), doc.page_count):
            dest = target(out, name, f"_{i + 1:03d}", "." + fmt)
            dest.write_bytes(doc[i].get_pixmap(dpi=int(o.get("dpi", 150))).tobytes(fmt, jpg_quality=92))
            result.append(dest)
    if not result:
        raise UserError("El PDF no contiene imágenes incrustadas.")
    return result


def pdf_to_text(files, o, out):
    result = []
    for path, name in files:
        doc, md = open_pdf(path), o.get("format") == "md"
        if md:
            import pymupdf4llm
            text = pymupdf4llm.to_markdown(doc)
        else:
            text = "\n\n".join(p.get_text(sort=True) for p in doc)
        if not text.strip():
            raise UserError("El PDF no tiene texto. Pásalo antes por OCR.")
        dest = target(out, name, ext=".md" if md else ".txt")
        dest.write_text(text, encoding="utf-8")
        result.append(dest)
    return result


def pdf_to_pdfa(files, o, out):
    from PIL import ImageCms
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    result = []
    for path, name in files:
        doc = open_pdf(path)
        doc.bake()
        doc.scrub(metadata=False, xml_metadata=False, hidden_text=False, remove_links=False, clean_pages=False,
                  redactions=False)
        for i in range(doc.page_count):
            fonts = doc.get_page_fonts(i, full=True)
            if all(f[1] != "n/a" or f[2] == "Type3" for f in fonts):
                continue
            # Fonts are missing: keep the look as an image plus invisible searchable text.
            page = doc[i]
            if page.rotation:
                page.remove_rotation()
            words = [(w[:4], w[4]) for w in page.get_text("words")]
            jpg, size = page.get_pixmap(dpi=200).tobytes("jpg", jpg_quality=90), page.rect
            doc.delete_page(i)
            page = doc.new_page(i, width=size.width, height=size.height)
            page.insert_image(page.rect, stream=jpg)
            invisible_text(page, words)
        dest = target(out, name, "_pdfa")
        with pikepdf.open(io.BytesIO(doc.tobytes(garbage=3, deflate=True))) as pdf:
            for key in ("/OpenAction", "/AA", "/AcroForm"):
                if key in pdf.Root:
                    del pdf.Root[key]
            profile = pdf.make_stream(icc, N=3, Alternate=pikepdf.Name.DeviceRGB)
            pdf.Root.OutputIntents = pikepdf.Array([pdf.make_indirect(pikepdf.Dictionary(
                Type=pikepdf.Name.OutputIntent, S=pikepdf.Name.GTS_PDFA1,
                OutputConditionIdentifier="sRGB", Info="sRGB", DestOutputProfile=profile))])
            for page in pdf.pages:
                for a in page.get("/Annots", []):
                    a.F = 4  # Printable and not hidden, as the standard requires.
            with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
                meta.load_from_docinfo(pdf.docinfo)
                meta["pdfaid:part"], meta["pdfaid:conformance"] = "2", "B"
            pdf.save(dest)
        if o.get("check"):
            note(out, verdict(dest)[1] + "\n")
        result.append(dest)
    return result


def verdict(path):
    import verapdf
    found = verapdf.check(path)
    if found["ok"]:
        return True, f"«{path.name}» cumple la norma {found['profile']}, según veraPDF."
    lines = [f"«{path.name}» no cumple la norma {found['profile']}. Reglas incumplidas: {len(found['failures'])}."]
    lines += [f"- {clause} ({times} veces): {text}" for clause, text, times in found["failures"]]
    return False, "\n".join(lines)


def check_pdfa(files, o, out):
    result = []
    for path, name in files:
        open_pdf(path).close()
        copy = out / Path(name).name
        shutil.copyfile(path, copy)
        text = verdict(copy)[1]
        copy.unlink()
        dest = target(out, name, "_informe", ".txt")
        dest.write_text(text, encoding="utf-8")
        note(out, text + "\n\n")
        result.append(dest)
    return result


# ---------- edit ----------

def grid_position(where, box, w, h, margin):
    v, _, hz = where.partition("-")
    x = {"left": margin, "center": (box.width - w) / 2, "right": box.width - w - margin}[hz]
    y = {"top": margin, "middle": (box.height - h) / 2, "bottom": box.height - h - margin}[v]
    return x, y


def watermark(files, o, out):
    kind = o.get("kind", "text")
    opacity = number(o.get("opacity", 30), 1, 100, "Opacidad") / 100
    angle = number(o.get("angle", 45), -360, 360, "Ángulo")
    from PIL import Image
    if kind == "image":
        if not o.get("image"):
            raise UserError("Elige la imagen de la marca de agua.")
        stamp = Image.open(o["image"]).convert("RGBA")
        k = number(o.get("size", 48), 4, 400, "Tamaño") * 4 / stamp.width
        w0, h0 = stamp.width * k, stamp.height * k
        stamp.putalpha(stamp.getchannel("A").point(lambda a: int(a * opacity)))
        buf = io.BytesIO()
        stamp.rotate(angle, expand=True, resample=Image.BICUBIC).save(buf, "PNG")
        data = buf.getvalue()
    else:
        text = (o.get("text") or "").strip()
        if not text:
            raise UserError("Escribe el texto de la marca de agua.")
        size = number(o.get("size", 48), 4, 400, "Tamaño")
        font = "hebo" if is_latin(text) else "china-s"
        w0, h0 = pymupdf.get_text_length(text, fontname=font, fontsize=size), size
    rad = math.radians(angle)
    w = abs(w0 * math.cos(rad)) + abs(h0 * math.sin(rad))
    h = abs(w0 * math.sin(rad)) + abs(h0 * math.cos(rad))

    def change(doc):
        xref = 0
        for i in parse_pages(o.get("pages"), doc.page_count):
            page = doc[i]
            if page.rotation:
                page.remove_rotation()
            if o.get("position") == "mosaic":
                spots = [(x, y) for y in range(10, int(page.rect.height), int(h + 60))
                         for x in range(10, int(page.rect.width), int(w + 60))]
            else:
                spots = [grid_position(o.get("position", "middle-center"), page.rect, w, h, 24)]
            over = o.get("layer", "over") == "over"
            for x, y in spots:
                if kind == "image":
                    xref = page.insert_image((x, y, x + w, y + h), stream=None if xref else data, xref=xref, overlay=over)
                else:
                    mid = pymupdf.Point(x + w / 2, y + h / 2)
                    page.insert_text(mid + (-w0 / 2, size * 0.35), text, fontsize=size, fontname=font,
                                     color=rgb(o.get("color")), fill_opacity=opacity, overlay=over,
                                     morph=(mid, pymupdf.Matrix(angle)))
    return each(files, out, "_marca", change)


def page_numbers(files, o, out):
    start = int(number(o.get("start", 1), 0, 1000000, "Número inicial"))
    size = number(o.get("size", 11), 4, 72, "Tamaño")
    template = o.get("template") or "{n}"

    def change(doc):
        pages = parse_pages(o.get("pages"), doc.page_count)
        for k, i in enumerate(pages):
            page = doc[i]
            if page.rotation:
                page.remove_rotation()
            text = template.replace("{n}", str(start + k)).replace("{total}", str(start + len(pages) - 1))
            w = pymupdf.get_text_length(text, fontsize=size)
            x, y = grid_position(o.get("position", "bottom-center"), page.rect, w, size, 26)
            page.insert_text((x, y + size * 0.8), text, fontsize=size, color=rgb(o.get("color")))
    return each(files, out, "_numerado", change)


def crop(files, o, out):
    box = o.get("box")
    if not box:
        raise UserError("Dibuja en la página el área que quieres conservar.")

    def change(doc):
        pages = range(doc.page_count) if o.get("all", True) else [int(box["page"])]
        for i in pages:
            page = doc[i]
            if page.rotation:
                page.remove_rotation()
            r = page.rect
            area = pymupdf.Rect(box["x"] * r.width, box["y"] * r.height, (box["x"] + box["w"]) * r.width,
                                (box["y"] + box["h"]) * r.height) & r
            if area.width < 5 or area.height < 5:
                raise UserError("El área de recorte es demasiado pequeña.")
            page.set_cropbox((area + (page.cropbox.x0, page.cropbox.y0) * 2) & page.mediabox)
    return each(files, out, "_recorte", change)


def data_url(value):
    m = re.fullmatch(r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)", value or "")
    if not m:
        raise UserError("Una imagen insertada no es válida.")
    return next(normal_image(io.BytesIO(base64.b64decode(m[2]))))


def put_text(page, rect, item):
    """Write text that keeps its size, using HTML layout for full Unicode support."""
    weight = "bold" if item.get("bold") else "normal"
    family = {"serif": "serif", "mono": "monospace"}.get(item.get("font"), "sans-serif")
    r, g, b = (int(c * 255) for c in rgb(item.get("color")))
    css = (f"* {{font-family:{family};font-size:{float(item.get('size', 12))}px;font-weight:{weight};"
           f"color:rgb({r},{g},{b});margin:0;padding:0;line-height:1.2}}")
    body = html.escape(item.get("text", "")).replace("\n", "<br>")
    # A div is used because paragraphs keep a default margin that shifts and shrinks the text.
    page.insert_htmlbox(rect, f"<div>{body}</div>", css=css + "body {margin:0}", scale_low=0.3)


def apply_items(doc, items):
    by_page = {}
    for it in items:
        by_page.setdefault(int(it["page"]), []).append(it)
    for pno, group in by_page.items():
        page = doc[pno]
        if page.rotation:
            page.remove_rotation()
        box = lambda it: pymupdf.Rect(it["x"], it["y"], it["x"] + it["w"], it["y"] + it["h"])
        # Secure redactions and replaced text go first so new content is not erased.
        secure = [it for it in group if it["type"] == "redact"]
        for it in secure:
            page.add_redact_annot(box(it), fill=rgb(it.get("color")), cross_out=False)
        if secure:
            page.apply_redactions(images=2, graphics=2, text=0)
        replaced = [it for it in group if it["type"] == "replace"]
        for it in replaced:
            r = box(it)
            # Shrink vertically so neighbouring lines are untouched.
            page.add_redact_annot(r + (0, r.height * 0.2, 0, -r.height * 0.2), fill=False, cross_out=False)
        if replaced:
            page.apply_redactions(images=0, graphics=0, text=0)
        for it in group:
            kind, r = it["type"], box(it)
            color, width = rgb(it.get("color")), float(it.get("stroke", 2))
            if kind == "replace" and it.get("text"):
                put_text(page, pymupdf.Rect(r.x0, r.y0, max(r.x1 + 4, page.rect.width - 18), r.y1 + 3), it)
            elif kind == "text" and it.get("text"):
                put_text(page, r, it)
            elif kind == "rect":
                page.draw_rect(r, color=color, width=width)
            elif kind == "oval":
                page.draw_oval(r, color=color, width=width)
            elif kind == "white":
                page.draw_rect(r, color=None, fill=(1, 1, 1))
            elif kind == "highlight":
                page.draw_rect(r, color=None, fill=color, fill_opacity=0.35)
            elif kind in ("ink", "line") and len(it.get("points", [])) > 1:
                page.draw_polyline([pymupdf.Point(*p) for p in it["points"]], color=color, width=width,
                                   lineCap=1, lineJoin=1)
            elif kind == "image":
                page.insert_image(r, stream=data_url(it["data"]))
            elif kind.startswith("field_"):
                w = pymupdf.Widget()
                w.rect, w.field_name = r, it.get("name") or f"campo_{pno + 1}_{int(r.x0)}_{int(r.y0)}"
                w.border_color, w.border_width, w.text_fontsize = (0.4, 0.45, 0.5), 1, 0
                if kind == "field_check":
                    w.field_type, w.field_value = pymupdf.PDF_WIDGET_TYPE_CHECKBOX, False
                elif kind == "field_list":
                    w.field_type = pymupdf.PDF_WIDGET_TYPE_COMBOBOX
                    w.choice_values = [c.strip() for c in (it.get("choices") or "").split(",") if c.strip()] or ["Opción 1"]
                    w.field_value = w.choice_values[0]
                else:
                    w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
                page.add_widget(w)


def edit(files, o, out):
    if not o.get("items"):
        raise UserError("Todavía no has hecho ningún cambio en la página.")
    return each(files[:1], out, "_editado", lambda d: apply_items(d, o["items"]))


def forms(files, o, out):
    values = {int(k): v for k, v in (o.get("values") or {}).items()}

    def change(doc):
        for page in doc:
            for w in page.widgets():
                if w.xref in values:
                    w.field_value = values[w.xref]
                    w.update()
        apply_items(doc, o.get("items") or [])
        if o.get("flatten"):
            doc.bake()
    return each(files[:1], out, "_formulario", change)


# ---------- security ----------

def protect(files, o, out):
    password = o.get("password") or ""
    if len(password) < 4:
        raise UserError("La contraseña debe tener al menos 4 caracteres.")
    allow = pikepdf.Permissions(extract=bool(o.get("copy")), print_lowres=bool(o.get("print", True)),
                                print_highres=bool(o.get("print", True)), modify_other=bool(o.get("modify")),
                                modify_annotation=bool(o.get("modify")), modify_assembly=bool(o.get("modify")),
                                modify_form=bool(o.get("modify")))
    result = []
    for path, name in files:
        open_pdf(path).close()
        dest = target(out, name, "_protegido")
        # Without a distinct owner password, permission limits could be lifted by any reader.
        owner = base64.b64encode(os.urandom(24)).decode()
        with pikepdf.open(path) as pdf:
            pdf.save(dest, encryption=pikepdf.Encryption(user=password, owner=owner, R=6, allow=allow))
        result.append(dest)
    return result


def unlock(files, o, out):
    result = []
    for path, name in files:
        dest = target(out, name, "_desbloqueado")
        try:
            with pikepdf.open(path, password=o.get("password") or "") as pdf:
                pdf.save(dest, encryption=False)
        except pikepdf.PasswordError:
            raise UserError(f"La contraseña de «{name}» no es correcta.") from None
        result.append(dest)
    return result


PATTERNS = {
    "email": r"[\w.+-]+@[\w-]+\.[\w.-]+",
    "phone": r"(?<!\d)(?:\+?\d{1,3}[ .-]?)?(?:\(?\d{2,4}\)?[ .-]?)\d{3,4}[ .-]?\d{4}(?!\d)",
    "card": r"(?<!\d)(?:\d[ -]?){12,15}\d(?!\d)",
    # Mexican identifiers. Check digits are not required: hiding too much is safer than too little.
    "curp": r"(?i)(?<!\w)[A-Z][AEIOUX][A-Z]{2}\d{6}[HMX][A-Z]{5}[A-Z\d]\d(?!\w)",
    "rfc": r"(?i)(?<!\w)[A-ZÑ&]{3,4}[ -]?\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])[ -]?[A-Z\d]{3}(?!\w)",
    "clabe": r"(?<!\d)(?:\d[ -]?){17}\d(?!\d)",
    "iban": r"(?i)(?<!\w)[A-Z]{2}\d{2}(?:[ -]?[A-Z\d]){11,30}(?!\w)",
}


def iban_part(text):
    """The longest prefix with valid control digits, since the match may run into the next words."""
    for end in range(len(text), 14, -1):
        code = re.sub(r"[ -]", "", text[:end]).upper()
        if len(code) >= 15 and text[end - 1] not in " -":
            if int("".join(str(int(c, 36)) for c in code[4:] + code[:4])) % 97 == 1:
                return text[:end]
    return None


def sensitive(text, kinds):
    found = set()
    for kind in kinds:
        hits = re.findall(PATTERNS[kind], text)
        found |= {p for p in map(iban_part, hits) if p} if kind == "iban" else set(hits)
    return found


def redact(files, o, out):
    items = o.get("items") or []
    terms = [t.strip() for t in (o.get("terms") or "").split(",") if t.strip()]
    kinds = [k for k in PATTERNS if o.get(k)]
    if not (items or terms or kinds):
        raise UserError("Marca zonas en la página, escribe palabras o elige datos que ocultar.")
    hits = 0

    def change(doc):
        nonlocal hits
        for page in doc:
            if page.rotation:
                page.remove_rotation()
            found = set(terms) | sensitive(page.get_text(), kinds)
            rects = [r for t in found if t.strip() for r in page.search_for(t)]
            hits += len(rects)
            for r in rects:
                page.add_redact_annot(r, fill=(0, 0, 0), cross_out=False)
            if rects:
                page.apply_redactions(images=2, graphics=2, text=0)
        if doc.name == str(files[0][0]):
            apply_items(doc, items)
        doc.set_metadata({})
        doc.del_xml_metadata()
    result = each(files, out, "_censurado", change)
    if not hits and not items:
        raise UserError("No se encontró ninguna coincidencia. Si es un escaneo, marca las zonas a mano.")
    if hits:
        note(out, f"Se ocultaron {hits} coincidencia(s). Revisa el resultado antes de compartirlo.")
    return result


def sign(files, o, out):
    items, cert = o.get("items") or [], o.get("cert", "none")
    if not items and cert == "none":
        raise UserError("Coloca tu firma en la página o elige un certificado digital.")
    path, name = files[0]
    doc = open_pdf(path)
    apply_items(doc, items)
    dest = target(out, name, "_firmado")
    if cert == "none":
        return [save(doc, dest)]
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import signers
    if cert == "p12":
        if not o.get("p12"):
            raise UserError("Elige tu archivo de certificado (.p12 o .pfx).")
        blob, secret = Path(o["p12"]).read_bytes(), (o.get("password") or "").encode()
    else:
        blob, secret = self_signed((o.get("signer") or "").strip()), None
    try:
        signer = signers.SimpleSigner.load_pkcs12_data(blob, other_certs=[], passphrase=secret)
    except Exception:
        signer = None
    if signer is None:
        raise UserError("No se pudo abrir el certificado. Revisa el archivo y su contraseña.")
    writer = IncrementalPdfFileWriter(io.BytesIO(doc.tobytes(garbage=3, deflate=True)))
    meta = signers.PdfSignatureMetadata(field_name=f"Pliego_{int(datetime.now().timestamp())}",
                                        reason=o.get("reason") or None, md_algorithm="sha256")
    with open(dest, "wb") as f:
        signers.sign_pdf(writer, meta, signer=signer, output=f)
    return [dest]


def self_signed(who):
    if not who:
        raise UserError("Escribe el nombre del firmante para crear el certificado.")
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import pkcs12
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, who[:64])])
    now = datetime.now(timezone.utc)
    usage = x509.KeyUsage(True, True, False, False, False, False, False, False, False)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=1095)).add_extension(usage, critical=True)
            .sign(key, hashes.SHA256()))
    return pkcs12.serialize_key_and_certificates(b"pliego", key, cert, None, serialization.NoEncryption())


def compare(files, o, out):
    if len(files) != 2:
        raise UserError("Añade exactamente dos PDF para compararlos.")
    docs = [open_pdf(p) for p, _ in files]
    for d in docs:
        for page in d:
            if page.rotation:
                page.remove_rotation()
    mode = o.get("mode", "text")
    zones = visual_zones(docs) if mode != "text" else []
    words = [[(p.number, pymupdf.Rect(w[:4]), w[4]) for p in d for w in p.get_text("words", sort=True)] for d in docs]
    if mode == "visual":
        words = [[], []]
    elif not all(words) and mode == "text":
        raise UserError("Uno de los PDF no tiene texto. Pásalo antes por OCR o usa la comparación visual.")
    changes = 0
    match = difflib.SequenceMatcher(None, [w[2] for w in words[0]], [w[2] for w in words[1]],
                                    autojunk=max(map(len, words)) > 8000)
    for tag, a0, a1, b0, b1 in match.get_opcodes():
        if tag == "equal":
            continue
        changes += 1
        for doc, group, color in ((docs[0], words[0][a0:a1], (.9, .35, .2)), (docs[1], words[1][b0:b1], (.1, .65, .45))):
            for pno, rect, _ in group:
                doc[pno].draw_rect(rect, color=None, fill=color, fill_opacity=0.35)
    for i, side, rect in zones:
        docs[side][i].draw_rect(rect, color=(.55, .2, .75), width=1.6)
    report, gap, top = pymupdf.open(), 16, 44
    for i in range(max(d.page_count for d in docs)):
        size = [d[min(i, d.page_count - 1)].rect for d in docs]
        page = report.new_page(width=size[0].width + size[1].width + gap * 3, height=max(s.height for s in size) + top + gap)
        x = gap
        for side, (doc, s) in enumerate(zip(docs, size)):
            put_text(page, pymupdf.Rect(x, 14, x + s.width, 38), {"text": files[side][1], "bold": True, "size": 12})
            area = pymupdf.Rect(x, top, x + s.width, top + s.height)
            if i < doc.page_count:
                page.show_pdf_page(area, doc, i)
            page.draw_rect(area, color=(.7, .75, .78), width=.7)
            x += s.width + gap
    dest = save(report, target(out, "comparacion.pdf"))
    lines = []
    if mode != "visual":
        lines.append("Los textos son idénticos." if not changes else
                     f"{changes} diferencia(s). Naranja: solo en el primero. Verde: solo en el segundo.")
    if mode != "text":
        pages = sorted({i + 1 for i, _, _ in zones})
        lines.append("Las páginas se ven iguales." if not zones else
                     f"Cambios visuales en la(s) página(s) {', '.join(map(str, pages))}, marcados con un recuadro morado.")
    lengths = [d.page_count for d in docs]
    if lengths[0] != lengths[1]:
        lines.append(f"El primero tiene {lengths[0]} páginas y el segundo {lengths[1]}.")
    note(out, "\n".join(lines))
    return [dest]


def visual_zones(docs, dpi=100):
    """Compare rendered pages. Returns [(page, document index, rect)] around each change."""
    import cv2
    import numpy as np
    zones, k = [], 72 / dpi
    total = min(d.page_count for d in docs)
    for i in range(total):
        progress(f"Comparando página {i + 1} de {total}")
        shots = []
        for d in docs:
            pix = d[i].get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB)
            shots.append(np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3))
        h, w = (max(s.shape[n] for s in shots) for n in (0, 1))
        shots = [cv2.copyMakeBorder(s, 0, h - s.shape[0], 0, w - s.shape[1], cv2.BORDER_CONSTANT, value=(255,) * 3)
                 for s in shots]
        # The blur ignores tiny antialiasing differences.
        diff = cv2.absdiff(*(cv2.GaussianBlur(s, (3, 3), 0) for s in shots)).max(axis=2)
        mask = cv2.dilate((diff > 28).astype("uint8"), np.ones((13, 13), np.uint8))
        for c in cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
            x, y, cw, ch = cv2.boundingRect(c)
            for side in (0, 1):
                rect = pymupdf.Rect(x * k, y * k, (x + cw) * k, (y + ch) * k) & docs[side][i].rect
                if not rect.is_empty:
                    zones.append((i, side, rect))
    return zones


# ---------- language ----------

STOP = set("""de la que el en y a los del se las por un para con no una su al lo como más pero sus le ya o este sí porque
esta entre cuando muy sin sobre también me hasta hay donde quien desde todo nos durante todos uno les ni contra otros ese
eso ante ellos e esto mí antes algunos qué unos yo otro otras otra él tanto esa estos mucho the of and to in is that it for
as was with be by on not he his but at are this have from or had an they which one you were her all their there been if
more when will would who so no what up its about than into them can only other could these may our we such""".split())


def summarize(files, o, out):
    """Quick mode picks the most representative sentences; the other one writes with a local model."""
    result, amount = [], int(o.get("length", 7))
    if o.get("mode") == "ai":
        import local_ai
        with local_ai.Model() as model:
            for path, name in files:
                text = "\n\n".join(b[4].replace("\n", " ").strip() for p in open_pdf(path)
                                   for b in p.get_text("blocks") if b[6] == 0)
                if len(text.split()) < 30:
                    raise UserError("No hay texto suficiente para resumir. Si es un escaneo, pásalo por OCR.")
                body = (f"# Resumen de {Path(name).stem}\n\n{local_ai.summarize(model, text, amount)}\n\n"
                        "Resumen escrito por una IA local: puede contener errores, compruébalo con el original.")
                dest = target(out, name, "_resumen", ".md")
                dest.write_text(body, encoding="utf-8")
                note(out, body + "\n\n")
                result.append(dest)
        return result
    for path, name in files:
        text = "\n".join(b[4].replace("\n", " ") for p in open_pdf(path) for b in p.get_text("blocks") if b[6] == 0)
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if len(s.split()) > 5]
        if not sentences:
            raise UserError("No hay texto suficiente para resumir. Si es un escaneo, pásalo por OCR.")
        tokens = [[w for w in re.findall(r"[^\W\d_]{3,}", s.lower()) if w not in STOP] for s in sentences]
        freq = Counter(w for t in tokens for w in set(t))
        scores = {i: sum(freq[w] for w in set(t)) / (len(set(t)) + 6) for i, t in enumerate(tokens)}
        chosen, seen = [], []
        for i in sorted(scores, key=scores.get, reverse=True):
            bag = set(tokens[i])
            if bag and all(len(bag & s) / len(bag | s) < 0.5 for s in seen):
                chosen.append(i)
                seen.append(bag)
            if len(chosen) == amount:
                break
        keys = ", ".join(w for w, _ in Counter(w for t in tokens for w in t).most_common(8))
        body = f"# Resumen de {Path(name).stem}\n\n**Temas:** {keys}\n\n" + "\n".join(f"- {sentences[i]}" for i in sorted(chosen))
        dest = target(out, name, "_resumen", ".md")
        dest.write_text(body, encoding="utf-8")
        result.append(dest)
        note(out, body + "\n\n")
    return result


INDEX_URL = "https://raw.githubusercontent.com/argosopentech/argospm-index/main/index.json"
_models = {}


def language_model(src, dst):
    """Load an offline Argos model, downloading it the first time it is used."""
    key = f"{src}_{dst}"
    if key in _models:
        return _models[key]
    folder = DATA / "models" / key
    if not folder.exists():
        import httpx
        try:
            entry = next((e for e in httpx.get(INDEX_URL, timeout=30).raise_for_status().json()
                          if e.get("from_code") == src and e.get("to_code") == dst), None)
            if not entry:
                return None
            with tempfile.TemporaryDirectory() as tmp:
                pack = Path(tmp) / "model.zip"
                with httpx.stream("GET", entry["links"][0], timeout=60, follow_redirects=True) as r, open(pack, "wb") as f:
                    r.raise_for_status()
                    for chunk in r.iter_bytes():
                        f.write(chunk)
                with zipfile.ZipFile(pack) as z:
                    z.extractall(Path(tmp) / "x")
                root = next((Path(tmp) / "x").rglob("sentencepiece.model")).parent
                folder.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(root, folder)
        except (httpx.HTTPError, StopIteration, zipfile.BadZipFile) as e:
            raise UserError("No se pudo descargar el modelo de idioma. Revisa tu conexión.") from e
    import ctranslate2
    import sentencepiece
    _models[key] = (ctranslate2.Translator(str(folder / "model"), device="cpu"),
                    sentencepiece.SentencePieceProcessor(str(folder / "sentencepiece.model")))
    return _models[key]


def translate_texts(texts, src, dst):
    model = language_model(src, dst)
    if model is None:
        if "en" in (src, dst):
            raise UserError("Esa combinación de idiomas no está disponible.")
        return translate_texts(translate_texts(texts, src, "en"), "en", dst)
    engine, sp = model
    parts, owner = [], []
    for i, t in enumerate(texts):
        for s in re.split(r"(?<=[.!?;:])\s+", t.strip()):
            if s:
                parts.append(sp.encode(s, out_type=str))
                owner.append(i)
    result = [[] for _ in texts]
    for i, r in zip(owner, engine.translate_batch(parts, max_batch_size=16, beam_size=2, replace_unknowns=True)):
        result[i].append("".join(r.hypotheses[0]).replace("\u2581", " ").strip())
    return [" ".join(r) for r in result]


def translate(files, o, out):
    src, dst = o.get("from", "en"), o.get("to", "es")
    if src == dst:
        raise UserError("Elige dos idiomas distintos.")
    if o.get("engine") == "ai":
        import local_ai
        with local_ai.Model() as model:
            return translate_files(files, out, dst, lambda texts: local_ai.translate(model, texts, src, dst))
    return translate_files(files, out, dst, lambda texts: translate_texts(texts, src, dst))


def translate_files(files, out, dst, work):
    result, skipped = [], 0
    for path, name in files:
        doc, any_text = open_pdf(path), False
        for page in doc:
            progress(f"Traduciendo página {page.number + 1} de {doc.page_count}")
            if page.rotation:
                page.remove_rotation()
            blocks = []
            for b in page.get_text("dict")["blocks"]:
                spans = [s for ln in b.get("lines", []) for s in ln["spans"] if s["text"].strip()]
                text = " ".join("".join(s["text"] for s in ln["spans"]).strip() for ln in b.get("lines", []))
                if spans and re.search(r"[^\W\d_]", text):
                    blocks.append((pymupdf.Rect(b["bbox"]), text, max(spans, key=lambda s: len(s["text"]))))
            if not blocks:
                continue
            any_text = True
            done = work([b[1] for b in blocks])
            skipped += sum(t is None for t in done)
            blocks, done = [b for b, t in zip(blocks, done) if t], [t for t in done if t]
            if not blocks:
                continue
            for rect, _, _ in blocks:
                page.add_redact_annot(rect, fill=False, cross_out=False)
            page.apply_redactions(images=0, graphics=0)
            for (rect, _, s), text in zip(blocks, done):
                put_text(page, rect + (0, 0, 6, 4), {"text": text, "size": s["size"], "bold": s["flags"] & 16,
                                                     "color": f"#{s['color'] & 0xFFFFFF:06x}"})
        if not any_text:
            raise UserError("El PDF no tiene texto. Pásalo antes por OCR.")
        doc.subset_fonts()
        result.append(save(doc, target(out, name, f"_{dst}")))
    if skipped:
        note(out, f"{skipped} fragmento(s) quedaron en el idioma original porque la traducción no era fiable.")
    return result


# ---------- catalogue ----------

def f(key, label, kind="text", default="", options=None, when=None, hint=None):
    return {"key": key, "label": label, "type": kind, "default": default, "options": options, "when": when, "hint": hint}


PAGES = f("pages", "Páginas", hint="Vacío = todas. Ejemplo: 1-3,5,8-")
NINE = [[f"{v}-{h}", f"{a} {b}"] for v, a in (("top", "Arriba"), ("middle", "Centro"), ("bottom", "Abajo"))
        for h, b in (("left", "izquierda"), ("center", "centro"), ("right", "derecha"))]
LANGS = [["es", "Español"], ["en", "Inglés"], ["fr", "Francés"], ["de", "Alemán"], ["it", "Italiano"], ["pt", "Portugués"]]
PDF, IMG = [".pdf"], sorted(IMAGE_EXT)
AI_HINT = "La IA local tarda más y la primera vez descarga el modelo (1,5 GB). Nada sale de este equipo."
TOOLS, OPS = [], {}


def tool(op, group, name, text, fields=(), accept=PDF, view=None, minimum=1):
    OPS[op.__name__] = op
    TOOLS.append({"id": op.__name__, "group": group, "name": name, "text": text, "fields": list(fields),
                  "accept": accept, "view": view, "min": minimum})


A, B, C, D, E, G = "Ordenar", "Mejorar", "Llevar a PDF", "Sacar de PDF", "Editar", "Proteger"
tool(merge, A, "Unir", "Junta varios PDF en uno, en el orden que elijas.",
     [f("bookmarks", "Crear un marcador por archivo", "checkbox", True)], minimum=2)
tool(split, A, "Dividir", "Separa un PDF en varios archivos.", [
    f("mode", "Dividir por", "select", "ranges", [["ranges", "Rangos"], ["every", "Cada cierto número de páginas"],
                                                   ["size", "Tamaño máximo"], ["bookmarks", "Marcadores"]]),
    f("ranges", "Rangos", default="1", when=["mode", "ranges"], hint="Cada rango es un archivo: 1-3,4-6"),
    f("every", "Páginas por archivo", "number", 1, when=["mode", "every"]),
    f("size", "Máximo por archivo (MB)", "number", 5, when=["mode", "size"])])
tool(organize, A, "Organizar páginas", "Mueve, gira, duplica o elimina páginas viéndolas.", view="organize")
tool(extract_pages, A, "Extraer páginas", "Crea un PDF solo con las páginas que indiques.", [f("pages", "Páginas", hint="Ejemplo: 1-3,5")])
tool(remove_pages, A, "Quitar páginas", "Elimina las páginas que no necesitas.", [f("pages", "Páginas a quitar", hint="Ejemplo: 2,4-6")])
tool(rotate, A, "Girar", "Gira todas las páginas o solo algunas.", [
    f("angle", "Giro", "select", "90", [["90", "90° a la derecha"], ["180", "180°"], ["270", "90° a la izquierda"]]), PAGES])
tool(bookmarks, A, "Editar marcadores", "Crea o corrige el índice del PDF.", view="bookmarks")
tool(compress, B, "Comprimir", "Reduce el peso conservando la mejor calidad posible.", [
    f("level", "Compresión", "select", "medium", [["low", "Ligera, máxima calidad"], ["medium", "Equilibrada"], ["high", "Fuerte, menor peso"],
                                                       ["target", "Hasta un tamaño"]]),
    f("target", "Tamaño máximo (MB)", "number", 5, when=["level", "target"], hint="Se conserva la mejor calidad que quepa."),
    f("gray", "Pasar a escala de grises", "checkbox", False)])
tool(repair, B, "Reparar", "Intenta recuperar un PDF dañado.")
tool(ocr, B, "Reconocer texto (OCR)", "Convierte escaneos en PDF donde puedes buscar y copiar.", [
    f("txt", "Guardar también el texto en .txt", "checkbox", False),
    f("force", "Procesar también páginas que ya tienen texto", "checkbox", False)])
tool(word_to_pdf, C, "Word a PDF", "Convierte documentos .docx.", accept=[".docx", ".doc", ".odt", ".rtf"])
tool(excel_to_pdf, C, "Excel a PDF", "Convierte hojas de cálculo .xlsx.",
     [f("fit", "Ajustar al ancho de la página", "checkbox", True)], accept=[".xlsx", ".xls", ".ods"])
tool(ppt_to_pdf, C, "PowerPoint a PDF", "Convierte presentaciones .pptx.", accept=[".pptx", ".ppt", ".odp"])
tool(image_to_pdf, C, "Imágenes a PDF", "Reúne fotos e imágenes en un PDF.", [
    f("size", "Tamaño de página", "select", "a4", [["a4", "A4"], ["letter", "Carta"], ["fit", "Igual que la imagen"]]),
    f("margin", "Margen", "select", "0", [["0", "Sin margen"], ["18", "Pequeño"], ["40", "Grande"]]),
    f("separate", "Un PDF por imagen", "checkbox", False)], accept=IMG)
tool(scan_to_pdf, C, "Escanear a PDF", "Usa la cámara o fotos: endereza la hoja y limpia la imagen.", [
    f("look", "Aspecto", "select", "color", [["color", "Color"], ["gray", "Grises"], ["bw", "Blanco y negro nítido"]]),
    f("crop", "Detectar y enderezar la hoja", "checkbox", True),
    f("ocr", "Reconocer el texto", "checkbox", True)], accept=IMG, view="camera")
tool(html_to_pdf, C, "Web a PDF", "Convierte una dirección web o un archivo HTML.",
     [f("url", "Dirección web", hint="https://…")], accept=[".html", ".htm"], minimum=0)
tool(pdf_to_word, D, "PDF a Word", "Obtén un .docx editable.")
tool(pdf_to_excel, D, "PDF a Excel", "Lleva las tablas a una hoja de cálculo.",
     [f("tables_only", "Solo tablas, ignorar el resto", "checkbox", False)])
tool(pdf_to_ppt, D, "PDF a PowerPoint", "Convierte cada página en una diapositiva.",
     [f("editable", "Texto editable", "checkbox", True)])
tool(pdf_to_image, D, "PDF a imagen", "Exporta páginas o extrae las imágenes incrustadas.", [
    f("mode", "Qué obtener", "select", "pages", [["pages", "Una imagen por página"], ["extract", "Imágenes incrustadas"]]),
    f("format", "Formato", "select", "jpg", [["jpg", "JPG"], ["png", "PNG"]], ["mode", "pages"]),
    f("dpi", "Resolución", "select", "150", [["96", "Pantalla, 96 ppp"], ["150", "Normal, 150 ppp"], ["300", "Impresión, 300 ppp"]], ["mode", "pages"]),
    f("pages", "Páginas", when=["mode", "pages"], hint="Vacío = todas")])
tool(pdf_to_text, D, "PDF a texto", "Extrae el contenido como texto o Markdown.",
     [f("format", "Formato", "select", "txt", [["txt", "Texto"], ["md", "Markdown"]])])
tool(pdf_to_pdfa, D, "PDF a PDF/A", "Prepara el documento para archivo a largo plazo (PDF/A-2b).",
     [f("check", "Comprobar el resultado con veraPDF", "checkbox", False)])
tool(check_pdfa, D, "Comprobar PDF/A", "Verifica con veraPDF si un documento cumple la norma. Necesita Java; "
     "la primera vez descarga veraPDF (12 MB).")
tool(edit, E, "Editar PDF", "Cambia textos, añade notas, dibujos, formas e imágenes.", view="edit")
tool(forms, E, "Formularios", "Rellena campos o crea los tuyos.",
     [f("flatten", "Fijar respuestas para que no se editen", "checkbox", False)], view="forms")
tool(watermark, E, "Marca de agua", "Estampa un texto o un logotipo.", [
    f("kind", "Tipo", "select", "text", [["text", "Texto"], ["image", "Imagen"]]),
    f("text", "Texto", default="BORRADOR", when=["kind", "text"]), f("image", "Imagen", "file", when=["kind", "image"], hint=",".join(IMG)),
    f("size", "Tamaño", "number", 48), f("color", "Color", "color", "#1f6f78", when=["kind", "text"]),
    f("opacity", "Opacidad (%)", "number", 30), f("angle", "Ángulo", "number", 45),
    f("position", "Posición", "select", "middle-center", NINE + [["mosaic", "Mosaico"]]),
    f("layer", "Capa", "select", "over", [["over", "Sobre el contenido"], ["under", "Detrás del contenido"]]), PAGES])
tool(page_numbers, E, "Numerar páginas", "Añade numeración con tu formato.", [
    f("template", "Formato", default="{n}", hint="Ejemplo: Página {n} de {total}"),
    f("position", "Posición", "select", "bottom-center", [n for n in NINE if not n[0].startswith("middle")]),
    f("start", "Empezar en", "number", 1), f("size", "Tamaño", "number", 11), f("color", "Color", "color", "#222222"), PAGES])
tool(crop, E, "Recortar", "Dibuja el área visible que quieres conservar.",
     [f("all", "Aplicar a todas las páginas", "checkbox", True)], view="crop")
tool(translate, E, "Traducir", "Traduce el texto conservando el diseño, sin enviar el documento a nadie.", [
    f("from", "Del", "select", "en", LANGS), f("to", "Al", "select", "es", LANGS,
      hint="La primera vez descarga el modelo de idioma (unos 100 MB). Después funciona sin conexión."),
    f("engine", "Método", "select", "fast", [["fast", "Rápido"], ["ai", "IA local"]], hint=AI_HINT)])
tool(summarize, E, "Resumir", "Extrae las frases más importantes o escribe un resumen con IA local.",
     [f("mode", "Método", "select", "quick", [["quick", "Rápido: frases del original"], ["ai", "IA local: texto redactado"]],
        hint=AI_HINT), f("length", "Extensión", "select", "7", [["4", "Breve"], ["7", "Media"], ["14", "Detallada"]])])
tool(sign, G, "Firmar", "Dibuja, escribe o sube tu firma, con certificado digital opcional.", [
    f("cert", "Certificado digital", "select", "none", [["none", "Sin certificado"], ["self", "Crear uno propio"], ["p12", "Usar mi .p12 / .pfx"]]),
    f("signer", "Nombre del firmante", when=["cert", "self"], hint="Detecta cambios, pero otros lectores no reconocerán la identidad."),
    f("p12", "Certificado", "file", when=["cert", "p12"], hint=".p12,.pfx"),
    f("password", "Contraseña del certificado", "password", when=["cert", "p12"]), f("reason", "Motivo (opcional)")], view="sign")
tool(protect, G, "Poner contraseña", "Cifra el PDF con AES de 256 bits.", [
    f("password", "Contraseña", "password"), f("print", "Permitir imprimir", "checkbox", True),
    f("copy", "Permitir copiar texto", "checkbox", False), f("modify", "Permitir modificar", "checkbox", False)])
tool(unlock, G, "Desbloquear", "Quita la contraseña que conoces y las restricciones.",
     [f("password", "Contraseña actual", "password", hint="Déjala vacía si el PDF se abre sin contraseña.")])
tool(redact, G, "Censurar", "Elimina de verdad información sensible, no solo la tapa.", [
    f("terms", "Palabras o frases", hint="Separadas por comas"), f("email", "Correos electrónicos", "checkbox", False),
    f("phone", "Teléfonos", "checkbox", False), f("card", "Números de tarjeta", "checkbox", False),
    f("curp", "CURP", "checkbox", False), f("rfc", "RFC", "checkbox", False), f("clabe", "CLABE", "checkbox", False),
    f("iban", "IBAN", "checkbox", False)], view="redact")
tool(clean_hidden, G, "Quitar datos ocultos", "Elimina autor, fechas, comentarios y adjuntos antes de compartir.", [
    f("metadata", "Autor, fechas y datos de las fotos", "checkbox", True), f("comments", "Comentarios y notas", "checkbox", True),
    f("attachments", "Archivos adjuntos", "checkbox", True), f("scripts", "Programas incrustados", "checkbox", True)])
tool(compare, G, "Comparar", "Resalta las diferencias entre dos versiones.", [
    f("mode", "Qué comparar", "select", "text", [["text", "Texto"], ["visual", "Aspecto: imágenes y diseño"], ["both", "Las dos cosas"]])],
     minimum=2)


def run(steps, files, out):
    """Run one or more steps in sequence. Returns (paths, note)."""
    out = Path(out)
    files = [(Path(p), n) for p, n in files]
    # Temporary files live inside the job folder, so they are removed even if the job is cancelled.
    (out / "tmp").mkdir(parents=True)
    tempfile.tempdir = str(out / "tmp")
    try:
        for i, (op, opts) in enumerate(steps):
            _status.update(file=out / "_progress.txt", prefix=f"Paso {i + 1} de {len(steps)}. " if len(steps) > 1 else "")
            progress("")
            folder = out / str(i)
            folder.mkdir()
            files = [(p, p.name) for p in OPS[op](files, opts, folder)]
    finally:
        tempfile.tempdir = None
    remark = folder / "_note.txt"
    return [str(p) for p, _ in files], remark.read_text(encoding="utf-8").strip() if remark.exists() else ""
