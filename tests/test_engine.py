"""Checks every tool with generated files. Usage: python tests/test_engine.py [--online] [t_name ...]

Tests run in parallel processes; each one has its own output folder.
"""
import io
import re
import sys
import tempfile
import time
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import pikepdf
import pymupdf

import engine

LINES = ["Informe anual de la compañía Niño y Peña", "Contacto: ana@ejemplo.com, teléfono 55 1234 5678",
         "La producción creció durante el segundo trimestre gracias a la inversión.",
         "El proyecto de energía solar redujo los costes de producción de la planta."]


def text_pdf(path, pages=3, changed=False):
    doc = pymupdf.open()
    for n in range(pages):
        page = doc.new_page()
        for i, line in enumerate(LINES):
            page.insert_text((60, 80 + i * 40), line.replace("solar", "eólica") if changed else line, fontsize=13)
        page.insert_text((60, 300), f"Hoja numero {n + 1}")
    doc.set_toc([[1, "Uno", 1], [1, "Dos", 2]] if pages > 1 else [])
    doc.save(path)
    return path


def scan_png(tmp):
    with pymupdf.open(text_pdf(tmp / "t.pdf", 1)) as d:
        d[0].get_pixmap(dpi=150).save(tmp / "scan.png")
    return tmp / "scan.png"


def run(tmp, op, files, **opts):
    fields = {f["key"]: f["default"] for t in engine.TOOLS if t["id"] == op for f in t["fields"]}
    paths, note = engine.run([(op, fields | opts)], [(p, Path(p).name) for p in files], tmp / f"out{time.time_ns()}")
    return [Path(p) for p in paths], note


def text(path):
    with pymupdf.open(path) as d:
        return "\n".join(p.get_text() for p in d)


def count(path):
    with pymupdf.open(path) as d:
        return d.page_count


def item(kind, x=60, y=400, w=150, h=30, **k):
    return {"type": kind, "page": 0, "x": x, "y": y, "w": w, "h": h, "color": "#cc0000", **k}


def t_organise(tmp):
    a, b = text_pdf(tmp / "a.pdf"), text_pdf(tmp / "b.pdf", 2)
    assert count(run(tmp, "merge", [a, b])[0][0]) == 5
    assert [count(p) for p in run(tmp, "split", [a], ranges="1-2,3")[0]] == [2, 1]
    assert len(run(tmp, "split", [a], mode="every", every=1)[0]) == 3
    assert len(run(tmp, "split", [a], mode="bookmarks")[0]) == 2
    assert sum(count(p) for p in run(tmp, "split", [a], mode="size", size=0.05)[0]) == 3
    assert "numero 3" in text(run(tmp, "extract_pages", [a], pages="3")[0][0])
    assert count(run(tmp, "remove_pages", [a], pages="2-")[0][0]) == 1
    out = run(tmp, "organize", [a, b], plan=[{"f": 1, "p": 1, "rot": 90}, {"blank": True}, {"f": 0, "p": 2}])[0][0]
    with pymupdf.open(out) as d:
        assert d.page_count == 3 and d[0].rotation == 90 and "numero 3" in d[2].get_text()
    with pymupdf.open(run(tmp, "rotate", [a], pages="2")[0][0]) as d:
        assert [p.rotation for p in d] == [0, 90, 0]


def t_compress_repair(tmp):
    import numpy as np
    from PIL import Image
    noise = Image.fromarray(np.random.default_rng(1).integers(0, 255, (300, 300, 3), "uint8")).resize((2400, 2400))
    noise.save(tmp / "big.jpg", quality=98)
    big = run(tmp, "image_to_pdf", [tmp / "big.jpg"])[0][0]
    assert run(tmp, "compress", [big])[0][0].stat().st_size < big.stat().st_size * 0.7
    a = text_pdf(tmp / "a.pdf")
    raw = a.read_bytes()
    (tmp / "bad.pdf").write_bytes(raw[:raw.rfind(b"xref")])
    assert "numero 3" in text(run(tmp, "repair", [tmp / "bad.pdf"])[0][0])


def t_ocr(tmp):
    img = scan_png(tmp)
    pdf = run(tmp, "image_to_pdf", [img])[0][0]
    assert not text(pdf).strip()
    outs, _ = run(tmp, "ocr", [pdf], txt=True)
    got = text(outs[0])
    print("OCR:", " | ".join(got.split("\n")[:4]))
    assert "Informe anual" in got and "ñ" in got and "producción" in got and outs[1].suffix == ".txt"


def t_scan(tmp):
    from PIL import Image
    sheet = Image.open(scan_png(tmp)).convert("RGB")
    photo = Image.new("RGB", (sheet.width + 500, sheet.height + 500), (50, 40, 35))
    photo.paste(sheet, (250, 250))
    photo.rotate(6, fillcolor=(50, 40, 35)).save(tmp / "photo.jpg")
    out = run(tmp, "scan_to_pdf", [tmp / "photo.jpg"], look="bw")[0][0]
    assert "Informe" in text(out)
    with pymupdf.open(out) as d:  # The dark desk around the sheet must be gone.
        assert d[0].get_pixmap(dpi=20, colorspace=pymupdf.csGRAY).pixel(12, 60)[0] > 200


def t_word(tmp):
    import docx
    d = docx.Document()
    d.add_heading("Título de prueba", 1)
    d.add_paragraph("Señal de acentuación")
    d.save(tmp / "w.docx")
    assert "acentuación" in text(run(tmp, "word_to_pdf", [tmp / "w.docx"])[0][0])


def t_excel(tmp):
    import openpyxl
    b = openpyxl.Workbook()
    for row in (["Producto", "Total"], ["Café", 1250.5], ["Té", 30]):
        b.active.append(row)
    b.save(tmp / "x.xlsx")
    pdf = run(tmp, "excel_to_pdf", [tmp / "x.xlsx"])[0][0]
    assert "Café" in text(pdf)
    sheet = openpyxl.load_workbook(run(tmp, "pdf_to_excel", [pdf])[0][0]).worksheets[0]
    values = [c for r in sheet.iter_rows(values_only=True) for c in r]
    assert "Café" in values and 1250.5 in values, values


def t_excel_fit(tmp):
    """Wide sheets with a chart fit in one page; the original is untouched."""
    if not engine.soffice():
        return
    import openpyxl
    from openpyxl.chart import BarChart, Reference
    b = openpyxl.Workbook()
    for n in range(4):
        b.active.append([n, n * 3] + [f"Columna {c}" for c in range(10)])
    chart = BarChart()
    chart.title = "Ventas"
    chart.add_data(Reference(b.active, min_col=2, min_row=1, max_row=4))
    b.active.add_chart(chart, "F7")
    b.save(tmp / "wide.xlsx")
    original = (tmp / "wide.xlsx").read_bytes()
    fitted = run(tmp, "excel_to_pdf", [tmp / "wide.xlsx"])[0][0]
    with pymupdf.open(fitted) as d:
        assert d.page_count == 1 and "Ventas" in d[0].get_text() and "Columna 9" in d[0].get_text()
        d[0].get_pixmap(dpi=80).save(Path(tempfile.gettempdir()) / "pliego_fit.png")
    assert (tmp / "wide.xlsx").read_bytes() == original
    assert count(run(tmp, "excel_to_pdf", [tmp / "wide.xlsx"], fit=False)[0][0]) > 1


def t_excel_old(tmp):
    """Legacy and OpenDocument sheets also fit."""
    if not engine.soffice():
        return
    import openpyxl
    b = openpyxl.Workbook()
    b.active.append([f"Columna {c}" for c in range(14)])
    b.save(tmp / "w.xlsx")
    for ext in ("xls", "ods"):
        engine.office_pdf(tmp / "w.xlsx", tmp / f"old.{ext}", ext)
        assert count(run(tmp, "excel_to_pdf", [tmp / f"old.{ext}"])[0][0]) == 1


def t_ppt(tmp):
    from pptx import Presentation
    a = text_pdf(tmp / "a.pdf", 2)
    deck = run(tmp, "pdf_to_ppt", [a])[0][0]
    p = Presentation(deck)
    assert len(p.slides) == 2 and any("Informe" in s.text_frame.text for s in p.slides[0].shapes if s.has_text_frame)
    pdf = run(tmp, "ppt_to_pdf", [deck])[0][0]
    assert count(pdf) == 2 and "Informe" in text(pdf)


def t_html(tmp):
    (tmp / "h.html").write_text("<meta charset=utf-8><h1>Página propia</h1>", encoding="utf-8")
    assert "Página propia" in text(run(tmp, "html_to_pdf", [tmp / "h.html"])[0][0])


def t_from_pdf(tmp):
    import docx
    a = text_pdf(tmp / "a.pdf")
    d = docx.Document(run(tmp, "pdf_to_word", [a])[0][0])
    assert any("Informe" in p.text for p in d.paragraphs)
    assert len(run(tmp, "pdf_to_image", [a])[0]) == 3
    assert run(tmp, "pdf_to_image", [a], format="png", pages="1")[0][0].read_bytes()[:4] == b"\x89PNG"
    pic = run(tmp, "image_to_pdf", [scan_png(tmp)])[0][0]
    assert len(run(tmp, "pdf_to_image", [pic], mode="extract")[0]) == 1
    for kind in ("txt", "md"):
        assert "compañía" in run(tmp, "pdf_to_text", [a], format=kind)[0][0].read_text("utf-8")


def t_pdfa(tmp):
    out = run(tmp, "pdf_to_pdfa", [text_pdf(tmp / "a.pdf")])[0][0]
    with pikepdf.open(out) as p, p.open_metadata() as m:
        assert m["pdfaid:part"] == "2" and "/OutputIntents" in p.Root
    assert "compañía" in text(out)


def t_edit(tmp):
    a = text_pdf(tmp / "a.pdf")
    with pymupdf.open(a) as d:
        d[0].set_rotation(90)
        d.save(tmp / "rot.pdf")
        d[0].set_rotation(0)
        box = d[0].search_for("Hoja numero 1")[0]
    png = __import__("base64").b64encode(scan_png(tmp).read_bytes()).decode()
    items = [item("replace", *box[:2], box.width, box.height, text="Texto nuevo ñ €", size=11), item("text", text="Nota añadida", size=14),
             item("rect"), item("oval"), item("highlight"), item("white", y=500), item("ink", points=[[10, 10], [90, 90]]),
             item("image", y=600, data="data:image/png;base64," + png)]
    got = text(run(tmp, "edit", [a], items=items)[0][0])
    first = got.split("Hoja numero 2")[0]
    assert "Texto nuevo ñ €" in got and "Nota añadida" in got and "numero 1" not in first and "energía solar" in got
    with pymupdf.open(run(tmp, "edit", [tmp / "rot.pdf"], items=[item("text", 100, 100, text="Derecho", size=14)])[0][0]) as d:
        r = d[0].search_for("Derecho")[0] * d[0].rotation_matrix
        assert abs(r.x0 - 100) < 5 and abs(r.y0 - 100) < 3, r


def t_forms(tmp):
    a = text_pdf(tmp / "a.pdf", 1)
    out = run(tmp, "forms", [a], items=[item("field_text", name="nombre"), item("field_check", y=450, w=15, h=15, name="ok"),
                                         item("field_list", y=500, name="talla", choices="S,M,L")])[0][0]
    with pymupdf.open(out) as d:
        ids = {w.field_name: w.xref for w in d[0].widgets()}
    filled = run(tmp, "forms", [out], values={str(ids["nombre"]): "José", str(ids["ok"]): True, str(ids["talla"]): "M"})[0][0]
    with pymupdf.open(filled) as d:
        v = {w.field_name: w.field_value for w in d[0].widgets()}
    assert v["nombre"] == "José" and v["talla"] == "M" and v["ok"] not in (False, "Off"), v
    flat = run(tmp, "forms", [filled], flatten=True)[0][0]
    with pymupdf.open(flat) as d:
        assert not list(d[0].widgets()) and "José" in d[0].get_text()


def t_stamps(tmp):
    a = text_pdf(tmp / "a.pdf")
    assert "BORRADOR" in text(run(tmp, "watermark", [a])[0][0])
    assert text(run(tmp, "watermark", [a], position="mosaic", size=20)[0][0]).count("BORRADOR") > 10
    with pymupdf.open(run(tmp, "watermark", [a], kind="image", image=str(scan_png(tmp)), layer="under")[0][0]) as d:
        assert d[2].get_images()
    assert "Página 2 de 3" in text(run(tmp, "page_numbers", [a], template="Página {n} de {total}")[0][0])
    with pymupdf.open(run(tmp, "crop", [a], box={"page": 0, "x": .1, "y": .1, "w": .5, "h": .5})[0][0]) as d:
        assert abs(d[1].rect.width - 595 * .5) < 2


def t_security(tmp):
    a = text_pdf(tmp / "a.pdf")
    locked = run(tmp, "protect", [a], password="clave-1")[0][0]
    with pymupdf.open(locked) as d:
        assert d.needs_pass
    for bad in ("", "otra"):
        try:
            run(tmp, "unlock", [locked], password=bad)
            raise AssertionError("wrong password accepted")
        except engine.UserError:
            pass
    assert "Informe" in text(run(tmp, "unlock", [locked], password="clave-1")[0][0])
    out = run(tmp, "redact", [a], terms="Peña", email=True, phone=True, items=[item("redact", 55, 145, 480, 25)])[0][0]
    got = text(out)
    assert "Peña" not in got and "ana@" not in got and "5678" not in got and got.count("trimestre") == 2, got


def t_sign(tmp):
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.sign.validation import validate_pdf_signature
    a = text_pdf(tmp / "a.pdf")
    p12 = tmp / "c.p12"
    p12.write_bytes(engine.self_signed("Prueba"))
    for opts in ({"cert": "self", "signer": "Ana Núñez"}, {"cert": "p12", "p12": str(p12), "password": ""}):
        out = run(tmp, "sign", [a], items=[item("text", text="Firmado", size=20)], **opts)[0][0]
        data = out.read_bytes()
        status = validate_pdf_signature(PdfFileReader(io.BytesIO(data)).embedded_signatures[0])
        assert status.intact and status.valid
    assert count(run(tmp, "sign", [a], items=[item("text", text="Firma", size=20)])[0][0]) == 3


def t_compare_summary(tmp):
    a, b = text_pdf(tmp / "a.pdf"), text_pdf(tmp / "b.pdf", changed=True)
    out, note = run(tmp, "compare", [a, b])
    assert note.startswith("3 ") and count(out[0]) == 3, note
    assert "idénticos" in run(tmp, "compare", [a, a])[1]
    assert "- " in run(tmp, "summarize", [a])[1]


def t_workflow(tmp):
    a, b = text_pdf(tmp / "a.pdf"), text_pdf(tmp / "b.pdf")
    paths, _ = engine.run([("merge", {}), ("page_numbers", {}), ("protect", {"password": "clave"})],
                          [(a, "a.pdf"), (b, "b.pdf")], tmp / "flow")
    with pymupdf.open(paths[0]) as d:
        assert d.needs_pass and d.authenticate("clave") and d.page_count == 6


def t_compress_target(tmp):
    """The result fits, and a looser limit keeps more quality than a tighter one."""
    import numpy as np
    from PIL import Image
    noise = Image.fromarray(np.random.default_rng(1).integers(0, 255, (300, 300, 3), "uint8")).resize((2400, 2400))
    noise.save(tmp / "big.jpg", quality=98)
    big = run(tmp, "image_to_pdf", [tmp / "big.jpg"])[0][0]
    mb = big.stat().st_size / 1048576
    sizes = [run(tmp, "compress", [big], level="target", target=mb * k)[0][0].stat().st_size / 1048576 for k in (.5, .1)]
    assert sizes[0] <= mb * .5 and sizes[1] <= mb * .1 and sizes[1] < sizes[0], (mb, sizes)
    out, note = run(tmp, "compress", [big], level="target", target=0.01)
    assert "no baja de" in note and out[0].stat().st_size < big.stat().st_size and len(list(out[0].parent.glob("*.trial"))) == 0
    a = text_pdf(tmp / "a.pdf")
    assert run(tmp, "compress", [a], level="target", target=5)[0][0].read_bytes() == a.read_bytes()


def t_hidden(tmp):
    from PIL import Image
    img = Image.new("RGB", (200, 200), "red")
    exif = Image.Exif()
    exif[315] = "Autor Secreto"
    img.save(tmp / "p.jpg", exif=exif, comment=b"Comentario Secreto")
    doc = pymupdf.open(text_pdf(tmp / "a.pdf"))
    doc[0].insert_image((300, 400, 400, 500), filename=tmp / "p.jpg")
    doc[0].add_text_annot((50, 50), "Nota Secreta")
    doc[0].insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(60, 60, 200, 90), "uri": "https://example.com"})
    doc.embfile_add("s.txt", b"Adjunto Secreto")
    doc.set_metadata({"author": "Ana Secreta", "title": "Titulo Secreto"})
    doc.set_xml_metadata("<x:xmpmeta xmlns:x='adobe:ns:meta/'>XMP Secreto</x:xmpmeta>")
    doc.save(tmp / "dirty.pdf")
    raw = lambda p: b"".join([p.read_bytes()] + [o.read_raw_bytes() if o.get("/Filter") == "/DCTDecode" else o.read_bytes()
                                                 for o in pikepdf.open(p).objects if isinstance(o, pikepdf.Stream)])
    assert raw(tmp / "dirty.pdf").count(b"Secret") >= 5
    out, note = run(tmp, "clean_hidden", [tmp / "dirty.pdf"])
    assert b"Secret" not in raw(out[0]), note
    assert "1 comentarios" in note and "1 archivos adjuntos" in note and "1 fotos" in note, note
    with pymupdf.open(out[0]) as d:
        assert d[0].get_links() and d[0].get_images() and "Informe" in d[0].get_text() and not d.metadata["author"]
        assert d[0].get_pixmap().pixel(350, 450) == (254, 0, 0) or d[0].get_pixmap().pixel(350, 450)[0] > 240
    kept, _ = run(tmp, "clean_hidden", [tmp / "dirty.pdf"], comments=False, attachments=False)
    with pymupdf.open(kept[0]) as d:
        assert len(list(d[0].annots())) == 1 and d.embfile_count() == 1


def t_bookmarks(tmp):
    a = text_pdf(tmp / "a.pdf")
    with pymupdf.open(a) as d:
        d.set_toc([[1, "Uno", 1, {"kind": pymupdf.LINK_GOTO, "page": 0, "to": pymupdf.Point(0, 200), "zoom": 0}], [1, "Dos", 2]])
        d.save(tmp / "b.pdf")
        exact = d.get_toc(simple=False)[0][3]["to"]
    rows = [{"level": 1, "title": "Inicio", "page": 1, "src": 0}, {"level": 5, "title": "Hijo ñ", "page": 3}, {"level": 1, "title": "Dos", "page": 2, "src": 1}]
    with pymupdf.open(run(tmp, "bookmarks", [tmp / "b.pdf"], rows=rows)[0][0]) as d:
        assert d.get_toc() == [[1, "Inicio", 1], [2, "Hijo ñ", 3], [1, "Dos", 2]], d.get_toc()
        assert abs(d.get_toc(simple=False)[0][3]["to"].y - exact.y) < 1
    with pymupdf.open(run(tmp, "bookmarks", [a], rows=[])[0][0]) as d:
        assert d.get_toc() == []
    for bad in ({"title": "", "page": 1}, {"title": "x", "page": 9}):
        try:
            run(tmp, "bookmarks", [a], rows=[bad])
            raise AssertionError("bad bookmark accepted")
        except engine.UserError:
            pass


def t_redact_ids(tmp):
    """Invented identifiers with the official formats."""
    secret = {"curp": "XEXX010101HNEXXXA4", "rfc": "XAXX010101000", "clabe": "032180000118359719", "iban": "GB82 WEST 1234 5698 7654 32"}
    doc = pymupdf.open()
    page = doc.new_page()
    for i, (k, v) in enumerate(secret.items()):
        page.insert_text((60, 80 + i * 30), f"Dato {k.upper()}: {v} fin")
    page.insert_text((60, 300), "Folio 12345 del 28/12/2026, total 1,250.00")
    doc.save(tmp / "ids.pdf")
    for k, v in secret.items():
        got = text(run(tmp, "redact", [tmp / "ids.pdf"], **{k: True})[0][0])
        assert v not in got and got.count("fin") == 4 and "Folio 12345" in got, (k, got)
        assert all(w in got for o, w in secret.items() if o != k), (k, got)


def t_compare_visual(tmp):
    a, b = text_pdf(tmp / "a.pdf"), tmp / "b.pdf"
    with pymupdf.open(a) as d:
        d[1].draw_rect((300, 500, 400, 560), color=(1, 0, 0), fill=(1, 0, 0))
        d.save(b)
    assert "idénticos" in run(tmp, "compare", [a, b])[1]  # Text alone cannot see it.
    out, note = run(tmp, "compare", [a, b], mode="visual")
    assert "página(s) 2," in note, note
    with pymupdf.open(out[0]) as d:
        assert d[1].get_drawings() and count(out[0]) == 3
    assert "se ven iguales" in run(tmp, "compare", [a, a], mode="visual")[1]
    both = run(tmp, "compare", [a, text_pdf(tmp / "c.pdf", changed=True)], mode="both")[1]
    assert both.startswith("3 ") and "1, 2, 3" in both, both
    pic = run(tmp, "image_to_pdf", [scan_png(tmp)])[0][0]
    assert "iguales" in run(tmp, "compare", [pic, pic], mode="visual")[1]


def t_old_office(tmp):
    """Legacy and OpenDocument texts and slides."""
    if not engine.soffice():
        return
    import docx
    from pptx import Presentation
    d = docx.Document()
    d.add_paragraph("Señal de acentuación")
    d.save(tmp / "w.docx")
    p = Presentation()
    p.slides.add_slide(p.slide_layouts[5]).shapes.title.text = "Señal de acentuación"
    p.save(tmp / "s.pptx")
    for source, op, kinds in (("w.docx", "word_to_pdf", ("doc", "odt", "rtf")), ("s.pptx", "ppt_to_pdf", ("ppt", "odp"))):
        for ext in kinds:
            engine.office_pdf(tmp / source, tmp / f"old.{ext}", ext)
            assert "Señal de acentuación" in text(run(tmp, op, [tmp / f"old.{ext}"])[0][0]), ext


def t_verapdf(tmp):
    a = text_pdf(tmp / "a.pdf")
    assert " cumple la norma PDF/A-2B" in run(tmp, "pdf_to_pdfa", [a], check=True)[1]
    note = run(tmp, "check_pdfa", [a])[1]
    assert "no cumple" in note and "\n- " in note, note
    # Scan, form, bookmarks and attached comments: the usual sources of trouble.
    scan = run(tmp, "image_to_pdf", [scan_png(tmp)])[0][0]
    form = run(tmp, "forms", [a], items=[item("field_text", name="n"), item("highlight")])[0][0]
    with pymupdf.open(a) as d:
        d[0].add_text_annot((50, 50), "nota")
        d[0].draw_rect((10, 10, 90, 90), fill=(1, 0, 0), fill_opacity=.4)
        d.save(tmp / "n.pdf")
    for p in (scan, form, tmp / "n.pdf"):
        note = run(tmp, "pdf_to_pdfa", [p], check=True)[1]
        assert " cumple la norma" in note and "no cumple" not in note, note


REPORT = """The city library opened in 1987 and was renovated in 2019 at a cost of 4.2 million euros.
It lends 120,000 books each year. The new reading room has 85 seats and is open until 21:00.
Visits grew by 14 percent after the renovation, mainly because of families with small children.
The council plans to open a second building in 2028 in the north of the city, near the train station.
The main risk of the project is the lack of staff, because three librarians will retire next year."""


def t_ai(tmp):
    doc = pymupdf.open()
    doc.new_page().insert_text((60, 80), REPORT, fontsize=10)
    doc.save(tmp / "en.pdf")
    start = time.time()
    summary = run(tmp, "summarize", [tmp / "en.pdf"], mode="ai", length="4")[1]
    middle = time.time()
    out, note = run(tmp, "translate", [tmp / "en.pdf"], engine="ai")
    print(f"IA: resumen {middle - start:.0f} s, traducción {time.time() - middle:.0f} s\n{summary}\n---\n{text(out[0])}\n{note}")
    body = summary.split("Resumen escrito")[0]
    assert "biblioteca" in body.lower() and " the " not in body.lower() and body.count("\n- ") >= 3
    figures = lambda t: set(re.findall(r"\d+", re.sub(r"(?<=\d)[.,](?=\d)", "", t)))
    assert figures(body) <= figures(REPORT), figures(body) - figures(REPORT)  # No invented numbers.
    assert "biblioteca" in text(out[0]).lower() and "120,000" in text(out[0]).replace(".000", ",000")


def t_online(tmp):
    doc = pymupdf.open()
    doc.new_page().insert_text((60, 80), "The house is big. The water is cold.", fontsize=14)
    doc.save(tmp / "en.pdf")
    got = text(run(tmp, "translate", [tmp / "en.pdf"])[0][0])
    print("Traducción:", got.strip())
    assert "casa" in got.lower() and "agua" in got.lower()
    assert "domain" in text(run(tmp, "html_to_pdf", [], url="https://example.com")[0][0])


def one(name):
    start = time.time()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        try:
            globals()[name](Path(tmp))
            return name, time.time() - start, ""
        except BaseException:
            return name, time.time() - start, traceback.format_exc()


if __name__ == "__main__":
    extra = {"t_online", "t_verapdf", "t_ai"}  # These need downloads the first time.
    chosen = [a for a in sys.argv[1:] if a.startswith("t_")]
    names = chosen or [n for n in list(globals()) if n.startswith("t_") and (n not in extra or "--online" in sys.argv)]
    failed = 0
    with ProcessPoolExecutor(4) as pool:
        for job in as_completed([pool.submit(one, n) for n in names]):
            name, seconds, error = job.result()
            failed += bool(error)
            print(f"{'FALLA' if error else 'ok':6}{name:20}{seconds:5.1f} s", error[-1500:], flush=True)
    print(f"{len(names) - failed} de {len(names)} correctas")
    sys.exit(bool(failed))
