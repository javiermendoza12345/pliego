"""Convert other formats to PDF."""
import base64
import html
import io
import re
import shutil
import subprocess
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

import pymupdf

from engine.base import chromium, invisible_text, NO_WINDOW, save, soffice, target, UserError
from engine.optimise import ocr_page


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
