"""Convert PDF to other formats."""
import io
import re
import shutil
from pathlib import Path

import pikepdf

from engine.base import invisible_text, note, open_pdf, parse_pages, target, UserError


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


def srgb_profile():
    from PIL import ImageCms
    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def finish_pdfa(data, dest):
    """Add the colour profile and the metadata that declare the standard."""
    with pikepdf.open(io.BytesIO(data)) as pdf:
        for key in ("/OpenAction", "/AA", "/AcroForm"):
            if key in pdf.Root:
                del pdf.Root[key]
        profile = pdf.make_stream(srgb_profile(), N=3, Alternate=pikepdf.Name.DeviceRGB)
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


def pdf_to_pdfa(files, o, out):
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
        finish_pdfa(doc.tobytes(garbage=3, deflate=True), dest)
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
