"""Runs the same engine inside a web browser (Pyodide).

Only what needs another program or a library without a browser build is replaced here.
"""
import asyncio
import hashlib
import html
import io
import json
import os
import re
import shutil
import sys
import types
import zipfile
from datetime import datetime
from pathlib import Path

import pymupdf

pymupdf.TOOLS.mupdf_display_errors(False)


def _missing(*_, **__):
    raise RuntimeError("Not available in the browser.")


# The engine imports pikepdf at the top of some files. Every function that uses it is replaced below.
sys.modules["pikepdf"] = types.SimpleNamespace(open=_missing)

import engine  # noqa: E402
from engine import base, bulk, catalogue, comparing, editing, from_pdf, optimise, security, signing, to_pdf, viewing  # noqa: E402
from engine.base import note, open_pdf, target, UserError  # noqa: E402

WORK = Path("/work")
WORK.mkdir(exist_ok=True)


# ---------- passwords and hidden data ----------
def protect(files, o, out):
    password = o.get("password") or ""
    if len(password) < 4:
        raise UserError("La contraseña debe tener al menos 4 caracteres.")
    allow = pymupdf.PDF_PERM_ACCESSIBILITY
    if o.get("print", True):
        allow |= pymupdf.PDF_PERM_PRINT | pymupdf.PDF_PERM_PRINT_HQ
    if o.get("copy"):
        allow |= pymupdf.PDF_PERM_COPY
    if o.get("modify"):
        allow |= pymupdf.PDF_PERM_MODIFY | pymupdf.PDF_PERM_ANNOTATE | pymupdf.PDF_PERM_FORM | pymupdf.PDF_PERM_ASSEMBLE
    result = []
    for path, name in files:
        dest = target(out, name, "_protegido")
        with open_pdf(path) as doc:
            # Without a distinct owner password, permission limits could be lifted by any reader.
            doc.save(dest, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=password,
                     owner_pw=hashlib.sha256(os.urandom(32)).hexdigest()[:32], permissions=allow)
        result.append(dest)
    return result


def unlock(files, o, out):
    result = []
    for path, name in files:
        try:
            doc = pymupdf.open(path)
        except Exception as e:
            raise UserError("No se pudo abrir el PDF. Prueba antes con «Reparar».") from e
        with doc:
            if doc.needs_pass and not doc.authenticate(o.get("password") or ""):
                raise UserError(f"La contraseña de «{name}» no es correcta.")
            dest = target(out, name, "_desbloqueado")
            doc.save(dest, encryption=pymupdf.PDF_ENCRYPT_NONE)
        result.append(dest)
    return result


def clean_hidden(files, o, out):
    result = []
    for path, name in files:
        doc, counts = open_pdf(path), {}
        root = doc.pdf_catalog()

        def drop(xref, key):
            if doc.xref_get_key(xref, key)[0] == "null":
                return 0
            doc.xref_set_key(xref, key, "null")
            return 1

        def add(label, n):
            counts[label] = counts.get(label, 0) + n
        pages = [doc.page_xref(i) for i in range(doc.page_count)]
        if o.get("attachments", True):
            add("archivos adjuntos", doc.embfile_count())
            drop(root, "Names/EmbeddedFiles")
            for x in [root, *pages]:
                drop(x, "AF")
        if o.get("scripts", True):
            add("programas incrustados", drop(root, "Names/JavaScript"))
            kind, value = doc.xref_get_key(root, "OpenAction")
            if kind == "xref":
                value = doc.xref_object(int(value.split()[0]), compressed=True)
            if kind != "null" and value.startswith("<<") and not re.search(r"/S\s*/GoTo\b", value):
                add("programas incrustados", drop(root, "OpenAction"))
            add("programas incrustados", sum(drop(x, "AA") for x in [root, *pages]))
        for page in doc:
            drop(page.xref, "Thumb")
            for annot in list(page.annots() or []):
                if annot.type[0] == pymupdf.PDF_ANNOT_FILE_ATTACHMENT and o.get("attachments", True):
                    add("archivos adjuntos", 1)
                    page.delete_annot(annot)
                elif o.get("comments", True):
                    add("comentarios y notas", 1)
                    page.delete_annot(annot)
                elif o.get("metadata", True):
                    for key in ("T", "M", "CreationDate"):
                        drop(annot.xref, key)
        if o.get("metadata", True):
            add("datos del documento", sum(bool(v) for k, v in doc.metadata.items() if k not in ("format", "encryption"))
                + bool(doc.xref_xml_metadata()))
            doc.set_metadata({})
            doc.del_xml_metadata()
            for x in range(1, doc.xref_length()):
                for key in ("Metadata", "PieceInfo", "LastModified"):
                    drop(x, key)
                if doc.xref_is_stream(x) and doc.xref_get_key(x, "Filter")[1] == "/DCTDecode":
                    raw = doc.xref_stream_raw(x)
                    plain = security.plain_jpeg(raw)
                    if len(plain) < len(raw):
                        parms = doc.xref_get_key(x, "DecodeParms")
                        doc.update_stream(x, plain, compress=False)
                        doc.xref_set_key(x, "Filter", "/DCTDecode")
                        if parms[0] != "null":
                            doc.xref_set_key(x, "DecodeParms", parms[1])
                        add("fotos con datos ocultos", 1)
        dest = target(out, name, "_limpio")
        doc.save(dest, garbage=3, no_new_id=bool(o.get("metadata", True)))
        doc.close()
        found = ", ".join(f"{n} {label}" for label, n in counts.items() if n)
        note(out, f"«{name}»: " + (f"se quitó {found}.\n" if found else "no tenía datos ocultos de los elegidos.\n"))
        result.append(dest)
    return result


# ---------- PDF/A ----------
def pdf_date(value):
    m = re.match(r"D:(\d{4})(\d\d)?(\d\d)?(\d\d)?(\d\d)?(\d\d)?(?:(Z)|([+-]\d\d)'?(\d\d)?)?", value or "")
    if not m:
        return None
    y, mo, d, h, mi, s, _, zh, zm = m.groups()
    return f"{y}-{mo or '01'}-{d or '01'}T{h or '00'}:{mi or '00'}:{s or '00'}" + (f"{zh}:{zm or '00'}" if zh else "Z")


def finish_pdfa(data, dest):
    """Add the colour profile and the metadata that declare the standard."""
    doc = pymupdf.open(stream=data, filetype="pdf")
    root = doc.pdf_catalog()
    for key in ("OpenAction", "AA", "AcroForm"):
        doc.xref_set_key(root, key, "null")
    profile = doc.get_new_xref()
    doc.update_object(profile, "<</N 3/Alternate/DeviceRGB>>")
    doc.update_stream(profile, (Path(__file__).parent / "srgb.icc").read_bytes(), new=True)
    doc.xref_set_key(root, "OutputIntents", "[<</Type/OutputIntent/S/GTS_PDFA1/OutputConditionIdentifier(sRGB)"
                                            f"/Info(sRGB)/DestOutputProfile {profile} 0 R>>]")
    for page in doc:
        for xref, *_ in page.annot_xrefs():
            doc.xref_set_key(xref, "F", "4")  # Printable and not hidden, as the standard requires.
    m, esc, parts = doc.metadata, lambda v: html.escape(v, quote=False), []
    if m.get("title"):
        parts.append(f'<dc:title><rdf:Alt><rdf:li xml:lang="x-default">{esc(m["title"])}</rdf:li></rdf:Alt></dc:title>')
    if m.get("author"):
        parts.append(f'<dc:creator><rdf:Seq><rdf:li>{esc(m["author"])}</rdf:li></rdf:Seq></dc:creator>')
    if m.get("subject"):
        parts.append(f'<dc:description><rdf:Alt><rdf:li xml:lang="x-default">{esc(m["subject"])}</rdf:li></rdf:Alt></dc:description>')
    for key, tag in (("keywords", "pdf:Keywords"), ("producer", "pdf:Producer"), ("creator", "xmp:CreatorTool")):
        if m.get(key):
            parts.append(f"<{tag}>{esc(m[key])}</{tag}>")
    for key, tag in (("creationDate", "xmp:CreateDate"), ("modDate", "xmp:ModifyDate")):
        if pdf_date(m.get(key)):
            parts.append(f"<{tag}>{pdf_date(m[key])}</{tag}>")
    doc.set_xml_metadata(
        '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?><x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description rdf:about="" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:pdf="http://ns.adobe.com/pdf/1.3/" '
        'xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmlns:pdfaid="http://www.aiim.org/pdfa/ns/id/">'
        "<pdfaid:part>2</pdfaid:part><pdfaid:conformance>B</pdfaid:conformance>" + "".join(parts)
        + '</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>')
    doc.save(dest, garbage=1, deflate=True)
    doc.close()


# ---------- Office to PDF ----------
STYLE = ("body{font-family:sans-serif;font-size:11pt}table{border-collapse:collapse}"
         "td,th{border:1px solid #bbb;padding:3px 6px}img{max-width:100%}")


def html_pdf(body, dest, css=""):
    """Flow HTML into A4 pages."""
    page, margin = pymupdf.paper_rect("a4"), 57
    story, more = pymupdf.Story(body or "<p></p>", user_css=STYLE), 1
    buffer = io.BytesIO()
    writer = pymupdf.DocumentWriter(buffer)
    while more:
        device = writer.begin_page(page)
        more, _ = story.place(page + (margin, margin, -margin, -margin))
        story.draw(device)
        writer.end_page()
    writer.close()
    dest.write_bytes(buffer.getvalue())
    return dest


def excel_to_pdf(files, o, out):
    """Draw every visible sheet as a grid, shrunk to the page width."""
    import openpyxl
    from openpyxl.utils import get_column_letter
    result, font, bold = [], pymupdf.Font("helv"), pymupdf.Font("hebo")
    other = pymupdf.Font("cjk")  # For alphabets that Helvetica does not have.
    for path, name in files:
        to_pdf.need_modern(path, ".xlsx")
        try:
            book = openpyxl.load_workbook(path, data_only=True)
        except (zipfile.BadZipFile, KeyError, ValueError) as e:
            raise UserError("No se pudo leer el archivo de Excel. Puede estar dañado o tener contraseña.") from e
        doc = pymupdf.open()
        for sheet in book.worksheets:
            if sheet.sheet_state != "visible" or sheet.max_row == 1 and sheet.max_column == 1 and sheet["A1"].value is None:
                continue
            spans = {(r.min_row, r.min_col): r for r in sheet.merged_cells.ranges}
            hidden = {(a, b) for r in spans.values() for a in range(r.min_row, r.max_row + 1)
                      for b in range(r.min_col, r.max_col + 1)} - set(spans)
            columns = range(1, sheet.max_column + 1)
            size, cells = 9, {}
            needed = dict.fromkeys(columns, 24.0)
            for row in sheet.iter_rows():
                for c in row:
                    if c.value is None and not (c.fill and c.fill.fill_type) or (c.row, c.column) in hidden:
                        continue
                    v, right, face = c.value, False, bold if c.font and c.font.b else font
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        right = True
                        v = f"{v:.0%}" if "%" in c.number_format else f"{v:,.2f}" if "0.00" in c.number_format else v
                    elif isinstance(v, datetime):
                        v = v.strftime("%d/%m/%Y")
                    color = c.fill.fgColor.rgb if c.fill and c.fill.fill_type == "solid" else None
                    fill = tuple(int(color[i:i + 2], 16) / 255 for i in (2, 4, 6)) if isinstance(color, str) and len(color) == 8 else None
                    text = "" if v is None else str(v)
                    if not all(face.has_glyph(ord(ch)) for ch in text if ch > " "):
                        face = other
                    cells[c.row, c.column] = (text, right, face, fill)
                    if (c.row, c.column) not in spans:
                        width = max((face.text_length(t, size) for t in text.split("\n")), default=0) + 8
                        needed[c.column] = max(needed[c.column], min(width, 260))
            for n in columns:
                if sheet.column_dimensions[get_column_letter(n)].hidden:
                    needed[n] = 0
            paper = pymupdf.paper_rect("a4-l" if sum(needed.values()) > 500 else "a4")
            area = paper + (34, 34, -34, -34)
            k = min(1, area.width / sum(needed.values()))
            left, x = {}, area.x0
            for n in columns:
                left[n], x = x, x + needed[n] * k
            left[sheet.max_column + 1] = x
            size *= k
            step = size * 1.35

            def lines_of(text, face, width):
                found = []
                for part in text.split("\n"):
                    line = ""
                    for word in part.split(" "):
                        trial = f"{line} {word}".strip()
                        if line and face.text_length(trial, size) > width:
                            found.append(line)
                            line = word
                        else:
                            line = trial
                    found.append(line)
                return found
            page = doc.new_page(width=paper.width, height=paper.height)
            page.insert_htmlbox((area.x0, area.y0, area.x1, area.y0 + 20), f"<b>{html.escape(sheet.title)}</b>")
            y = area.y0 + 24
            writer = pymupdf.TextWriter(page.rect)
            for r in range(1, sheet.max_row + 1):
                if sheet.row_dimensions[r].hidden:
                    continue
                row = {}
                for n in columns:
                    if (r, n) in cells:
                        text, right, face, fill = cells[r, n]
                        end = min(spans[r, n].max_col if (r, n) in spans else n, sheet.max_column)
                        x0, x1 = left[n], left[end + 1]
                        row[n] = (x0, x1, lines_of(text, face, x1 - x0 - 6 * k), right, face, fill)
                high = max([len(v[2]) for v in row.values()] or [1]) * step + 4 * k
                if y + high > area.y1 and y > area.y0 + 30:
                    writer.write_text(page)
                    page = doc.new_page(width=paper.width, height=paper.height)
                    writer, y = pymupdf.TextWriter(page.rect), area.y0
                shape = page.new_shape()
                for n, (x0, x1, lines, right, face, fill) in row.items():
                    shape.draw_rect((x0, y, x1, y + high))
                    shape.finish(color=(.73, .73, .73), fill=fill, width=.5)
                shape.commit()
                for x0, x1, lines, right, face, _ in row.values():
                    for i, line in enumerate(lines):
                        if line:
                            at = x1 - 3 * k - face.text_length(line, size) if right else x0 + 3 * k
                            writer.append((at, y + 2 * k + size + i * step), line, font=face, fontsize=size)
                y += high
            writer.write_text(page)
        if not doc.page_count:
            raise UserError(f"«{name}» no tiene hojas con datos.")
        doc.subset_fonts()
        result.append(base.save(doc, target(out, name)))
    return result


def ppt_to_pdf(files, o, out):
    from pptx import Presentation
    result, pt = [], lambda v: (v or 0) / 12700
    for path, name in files:
        to_pdf.need_modern(path, ".pptx")
        try:
            deck = Presentation(path)
        except Exception as e:
            raise UserError("No se pudo leer la presentación. Puede estar dañada o tener contraseña.") from e
        doc = pymupdf.open()

        def paragraphs(frame):
            parts = []
            for p in frame.paragraphs:
                runs = []
                for r in p.runs:
                    color = ""
                    try:
                        if r.font.color and r.font.color.rgb:
                            color = f"color:#{r.font.color.rgb};"
                    except AttributeError:
                        pass  # Theme colours have no direct RGB value.
                    runs.append(f'<span style="font-size:{r.font.size.pt if r.font.size else 18}pt;{color}'
                                f'{"font-weight:bold;" if r.font.bold else ""}">{html.escape(r.text)}</span>')
                align = {2: "center", 3: "right"}.get(int(p.alignment or 1), "left")
                parts.append(f'<p style="margin:0 0 4pt;text-align:{align}">{"".join(runs) or "&nbsp;"}</p>')
            return "".join(parts)

        def draw(page, shapes):
            for s in shapes:
                if s.shape_type == 6:  # Group
                    draw(page, s.shapes)
                    continue
                box = pymupdf.Rect(pt(s.left), pt(s.top), pt(s.left) + pt(s.width), pt(s.top) + pt(s.height))
                if box.is_empty:
                    continue
                if hasattr(s, "image"):
                    try:
                        page.insert_image(box, stream=s.image.blob, keep_proportion=False)
                    except Exception:
                        pass  # Vector formats such as EMF cannot be drawn.
                elif getattr(s, "has_table", False) and s.has_table:
                    rows = "".join("<tr>" + "".join(f"<td>{paragraphs(c.text_frame)}</td>" for c in r.cells) + "</tr>" for r in s.table.rows)
                    page.insert_htmlbox(box, f"<table>{rows}</table>", css=STYLE, scale_low=0)
                elif s.has_text_frame and s.text_frame.text.strip():
                    page.insert_htmlbox(box, paragraphs(s.text_frame), css="body{font-family:sans-serif}", scale_low=0)
        for slide in deck.slides:
            draw(doc.new_page(width=pt(deck.slide_width), height=pt(deck.slide_height)), slide.shapes)
        if not doc.page_count:
            raise UserError(f"«{name}» no tiene diapositivas.")
        result.append(base.save(doc, target(out, name)))
    return result


# ---------- text recognition ----------
# JavaScript recognises the images, so a job runs once to collect them and again with their text.
known, wanted = {}, {}


def ocr_page(page, dpi=200):
    png = page.get_pixmap(dpi=dpi, alpha=False).tobytes("png")
    key = hashlib.sha256(png).hexdigest()
    if key not in known:
        wanted[key] = png
        return []
    k = 72 / dpi
    return [(pymupdf.Rect(*box) * k, text) for box, text in known[key]]


for op in (protect, unlock, clean_hidden, excel_to_pdf, ppt_to_pdf):
    catalogue.OPS[op.__name__] = op
from_pdf.finish_pdfa = finish_pdfa
to_pdf.html_pdf = html_pdf
to_pdf.ocr_page = optimise.ocr_page = ocr_page


class Loop(asyncio.BaseEventLoop):
    """Runs a coroutine to its end without giving way to JavaScript. There is no network to wait for."""

    def __init__(self):
        super().__init__()
        self._selector = types.SimpleNamespace(select=lambda timeout: [])

    def _process_events(self, events):
        pass

    def _write_to_self(self):
        pass

    def run_in_executor(self, executor, func, *args):
        future = self.create_future()
        future.set_result(func(*args))
        return future


def finish(coroutine, **_):
    outer, loop = asyncio._get_running_loop(), Loop()
    asyncio._set_running_loop(None)
    try:
        return loop.run_until_complete(coroutine)
    finally:
        asyncio._set_running_loop(outer)


asyncio.run = finish
_check = signing.check_signature


def check_signature(sig, roots, others):
    """The browser does not lend its list of trusted certificates."""
    who, verdict, details = _check(sig, roots, others)
    return who, verdict, [d.replace("Windows no reconoce el certificado", "la versión web no trae certificados de confianza para comprobarlo")
                          .replace("que Windows no reconoce", "que la versión web no puede comprobar") for d in details]


signing.check_signature = check_signature
signing.windows_certificates = lambda: ([], [])


# ---------- called from worker.js ----------
def shown(action, *args):
    """Return (error, value) so that JavaScript can tell messages for the user from failures."""
    try:
        return None, action(*args)
    except (LookupError, UserError) as e:
        return str(e), None


def run(job, steps, files, send):
    folder = WORK / job
    shutil.rmtree(folder, ignore_errors=True)
    wanted.clear()
    report = lambda text: send(catalogue._status["prefix"] + text)
    for module in (base, bulk, catalogue, comparing, optimise, signing):
        if hasattr(module, "progress"):
            module.progress = report
    try:
        paths, remark = catalogue.run([(s["tool"], s["options"]) for s in json.loads(steps)], json.loads(files), folder)
    except UserError as e:
        if not wanted:
            return json.dumps({"error": str(e)})
        paths = []
    except Exception:
        if not wanted:
            raise
        paths = []
    finally:
        catalogue._status["file"] = None
    if wanted:
        return json.dumps({"wanted": list(wanted)})
    return json.dumps({"files": [[p, Path(p).name] for p in paths], "note": remark})


def learn(texts):
    for key, lines in json.loads(texts).items():
        known[key] = [(line["box"], line["text"]) for line in lines]


def bundle(items):
    """A ZIP with [(path, name)], without repeated names."""
    used, buffer = set(), io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for n, (path, name) in enumerate(json.loads(items), 1):
            name = name if name not in used else f"{n}_{name}"
            used.add(name)
            z.write(path, name)
    return buffer.getvalue()
