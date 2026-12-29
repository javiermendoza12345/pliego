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
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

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
    # The dots of a web address are not a file extension.
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_port
        made = run(tmp, "html_to_pdf", [], url=f"http://127.0.0.1:{port}/h.html")[0][0]
        server.shutdown()
    assert made.name == f"127.0.0.1_{port}.pdf" and "Página propia" in text(made)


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


def refused(tmp, op, files, expect, **opts):
    try:
        run(tmp, op, files, **opts)
    except engine.UserError as e:
        assert expect in str(e), e
    else:
        raise AssertionError(f"{op} should have refused: {expect}")


def t_verify(tmp):
    from engine import signing
    a = text_pdf(tmp / "a.pdf")
    check = lambda p: run(tmp, "verify_signatures", [p])[1]
    assert "No tiene firmas digitales" in check(a)
    one = run(tmp, "sign", [a], cert="self", signer="Ana Núñez", reason="Prueba")[0][0]
    note = check(one)
    assert "Firma 1: Ana Núñez" in note and "ÍNTEGRA: el documento no ha cambiado" in note, note
    assert "sin acreditar" in note and "Motivo: Prueba" in note and "reloj del firmante" in note, note
    # A second certificate keeps the first signature; drawing on the page breaks it and says so.
    two = run(tmp, "sign", [one], cert="self", signer="Luis")[0][0]
    note = check(two)
    assert note.count("ÍNTEGRA") == 2 and "solo se añadieron firmas" in note, note
    drawn, warn = run(tmp, "sign", [one], cert="self", signer="Luis", items=[item("text", text="x")])
    assert "dejan de ser válidas" in warn, warn
    assert "ÍNTEGRA: después" not in check(drawn[0])
    # Changed after signing, with an update and by replacing bytes.
    with pymupdf.open(one) as d:
        d[0].insert_text((60, 500), "Cláusula nueva")
        d.save(tmp / "later.pdf", incremental=False, encryption=pymupdf.PDF_ENCRYPT_KEEP)
    (tmp / "added.pdf").write_bytes(one.read_bytes())
    with pymupdf.open(tmp / "added.pdf") as d:
        d[0].insert_text((60, 500), "Cláusula nueva")
        d.saveIncr()
    assert "MODIFICADO" in check(tmp / "added.pdf"), check(tmp / "added.pdf")
    assert "ÍNTEGRA" not in check(tmp / "later.pdf")
    data = bytearray(one.read_bytes())
    data[data.index(b"/MediaBox")+ 11] ^= 1
    (tmp / "bytes.pdf").write_bytes(data)
    assert "NO VÁLIDA" in check(tmp / "bytes.pdf"), check(tmp / "bytes.pdf")
    # A certificate issued by an authority that the system trusts.
    root, blob = authority()
    (tmp / "c.p12").write_bytes(blob)
    good = run(tmp, "sign", [a], cert="p12", p12=str(tmp / "c.p12"), password="abc")[0][0]
    assert "sin confirmar" in check(good), check(good)
    real, signing.windows_certificates = signing.windows_certificates, lambda: ([root], [])
    try:
        assert "reconocida, emitida por Autoridad" in check(good), check(good)
    finally:
        signing.windows_certificates = real


def authority():
    """(root certificate, .p12 of a person) made for this test."""
    from datetime import datetime, timedelta, timezone

    from asn1crypto import x509 as asn1
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import pkcs12
    now, keys = datetime.now(timezone.utc), [rsa.generate_private_key(65537, 2048) for _ in range(2)]
    names = [x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, n)]) for n in ("Autoridad", "Persona")]
    certs = [x509.CertificateBuilder().subject_name(names[i]).issuer_name(names[0]).public_key(keys[i].public_key())
             .serial_number(i + 1).not_valid_before(now - timedelta(1)).not_valid_after(now + timedelta(30))
             .add_extension(x509.BasicConstraints(i == 0, None), True)
             .add_extension(x509.SubjectKeyIdentifier.from_public_key(keys[i].public_key()), False)
             .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(keys[0].public_key()), False)
             .add_extension(x509.KeyUsage(i == 1, False, False, False, False, i == 0, i == 0, False, False), True)
             .sign(keys[0], hashes.SHA256()) for i in (0, 1)]
    blob = pkcs12.serialize_key_and_certificates(b"p", keys[1], certs[1], None, serialization.BestAvailableEncryption(b"abc"))
    return asn1.Certificate.load(certs[0].public_bytes(serialization.Encoding.DER)), blob


def t_fill_batch(tmp):
    import datetime

    import openpyxl
    a = text_pdf(tmp / "a.pdf", 1)
    form = run(tmp, "forms", [a], items=[item("field_text", name="Nombre"), item("field_text", y=440, name="Fecha de ingreso"),
                                         item("field_check", y=480, w=20, h=20, name="activo"),
                                         item("field_list", y=520, name="Área", choices="Ventas,Taller")])[0][0]
    values = lambda p: {w.field_name: w.field_value for w in pymupdf.open(p)[0].widgets()}
    blank, note = run(tmp, "fill_batch", [form])
    sheet = openpyxl.load_workbook(blank[0]).active
    assert [c.value for c in sheet[1]] == ["Nombre", "Fecha de ingreso", "activo", "Área"], note
    book = openpyxl.Workbook()
    for row in (["NOMBRE", "fecha  de ingreso", "Activo", "area", "Sobra"], ["Ana Núñez S.A.", datetime.datetime(2026, 3, 5), "Sí", "taller", 1],
                [None] * 5, ["Luis", "ayer", "no", "Ventas", 2]):
        book.active.append(row)
    book.save(tmp / "t.xlsx")
    out, note = run(tmp, "fill_batch", [form, tmp / "t.xlsx"], name="Alta {nombre}: {n}")
    assert [p.name for p in out] == ["Alta Ana Núñez S.A.- 1.pdf", "Alta Luis- 2.pdf"], out
    got = values(out[0])
    assert got["Nombre"] == "Ana Núñez S.A." and got["Fecha de ingreso"] == "05/03/2026" and got["Área"] == "Taller", got
    assert got["activo"] not in (False, "Off", "") and values(out[1])["activo"] in (False, "Off", ""), got
    assert "2 fila(s)" in note and "Sobra" in note, note
    single = run(tmp, "fill_batch", [form, tmp / "t.xlsx"], single=True)[0]
    assert count(single[0]) == 2 and "Ana Núñez" in text(single[0]) and "Luis" in text(single[0])
    (tmp / "t.csv").write_bytes("Nombre;Otra\nPeña;1\n".encode("cp1252"))
    out, note = run(tmp, "fill_batch", [form, tmp / "t.csv"], flatten=True)
    assert "Peña" in text(out[0]) and not values(out[0]) and "Campos sin columna" in note, note
    (tmp / "bad.csv").write_text("X,Y\n1,2\n", encoding="utf-8")
    refused(tmp, "fill_batch", [form, tmp / "bad.csv"], "Ninguna columna coincide")
    refused(tmp, "fill_batch", [form, tmp / "t.xlsx"], "no tiene la columna «zona»", name="{zona}")
    refused(tmp, "fill_batch", [a, tmp / "t.xlsx"], "no tiene campos")
    refused(tmp, "fill_batch", [tmp / "t.xlsx"], "un solo formulario")


def t_rename(tmp):
    from engine.bulk import find_date, safe_name
    for given, wanted in (("Expedida el 28 de diciembre de 2026.", "2026-12-28"), ("Fecha: 05/03/2026", "2026-03-05"),
                          ("45/13/2026 y 2026-1-9", "2026-01-09"), ("December 3, 2025", "2025-12-03"), ("Tel 55 1234", ""),
                          ("1 marzo del 2024", "2024-03-01")):
        assert find_date(given) == wanted, (given, find_date(given))
    assert safe_name("CON") == "_CON" and safe_name('a/b:c*?"<>|.') == "a-b-c"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((60, 60), "Factura de servicios", fontsize=22)
    for i, line in enumerate(("Factura No. A-1234", "Fecha: 28/12/2026", "RFC XAXX010101000", "Cliente: Taller Peña S.A. de C.V.",
                              "Subtotal: 1,000.00", "Total: $1,160.00 MXN")):
        page.insert_text((60, 100 + i * 25), line)
    doc.save(tmp / "escaneo 7.pdf")
    a = tmp / "escaneo 7.pdf"
    name = lambda **o: run(tmp, "rename", [a], **o)[0][0].name
    assert name(template="{fecha}_{folio}_{rfc}") == "2026-12-28_A-1234_XAXX010101000.pdf", name(template="{fecha}_{folio}_{rfc}")
    assert name(template="{dato} {total}", label="cliente:") == "Taller Peña S.A. de C.V 1,160.00.pdf", name(template="{dato} {total}", label="cliente:")
    assert name() == "2026-12-28 Factura de servicios.pdf", name()
    out, note = run(tmp, "rename", [a, a], template="{folio}")
    assert [p.name for p in out] == ["A-1234.pdf", "A-1234 (2).pdf"] and out[0].read_bytes() == a.read_bytes(), out
    b = text_pdf(tmp / "sin datos.pdf")
    out, note = run(tmp, "rename", [b, a], template="{folio} - {fecha}")
    assert out[0].name == "sin datos.pdf" and "no se encontró" in note, note
    gap = run(tmp, "rename", [a], template="{dato} - {fecha}", label="Proveedor:")
    assert gap[0][0].name == "2026-12-28.pdf" and "falta: dato" in gap[1], gap
    refused(tmp, "rename", [a], "«folios»", template="{folios}")
    refused(tmp, "rename", [a], "al menos un dato", template="hola")
    refused(tmp, "rename", [a], "Para usar {dato}", template="{dato}")


def t_passages(tmp):
    """The right passage reaches the model, without loading the model."""
    from engine import language
    doc = pymupdf.open()
    for i in range(30):
        page = doc.new_page()
        extra = "La garantía cubre 18 meses desde la entrega del equipo." if i == 21 else ""
        page.insert_textbox((50, 50, 550, 700), f"Capítulo {i}. {extra} " + "El proveedor revisa la planta cada semana y anota el consumo. " * 12)
    doc.save(tmp / "long.pdf")
    with pymupdf.open(tmp / "long.pdf") as d:
        parts = language.passages(d)
    found = language.relevant(parts, "¿Cuántos meses dura la garantia?")
    assert 0 < len(found) <= language.PASSAGES and any(p == 22 and "18 meses" in t for p, t in found), [p for p, _ in found]
    assert language.relevant(parts, "zanahoria") == []
    assert "Ninguna palabra" in run(tmp, "ask", [tmp / "long.pdf"], question="¿zanahoria?")[1]
    refused(tmp, "ask", [tmp / "long.pdf"], "Escribe tu pregunta")


def t_ask(tmp):
    doc = pymupdf.open()
    doc.new_page().insert_text((60, 80), "Contrato de arrendamiento\nEl arrendador es Tomás Ruiz y la arrendataria es Elena Soto.\n"
                               "La renta mensual es de 12,500 pesos y se paga el día 5 de cada mes.\n"
                               "El contrato termina el 30 de junio de 2028. El depósito equivale a dos meses de renta.")
    doc.new_page().insert_text((60, 80), "Se permiten mascotas pequeñas. Está prohibido subarrendar el local sin permiso escrito.")
    doc.save(tmp / "c.pdf")
    for question, wanted in (("¿Cuánto se paga de renta al mes?", "12,500"), ("¿Cuándo termina el contrato?", "2028"),
                             ("¿Quién es la arrendataria?", "Elena"), ("¿Qué color tienen las paredes del contrato?", "No encuentro")):
        start = time.time()
        note = run(tmp, "ask", [tmp / "c.pdf"], question=question)[1]
        print(f"{time.time() - start:.0f} s | {note}\n")
        assert wanted in note.replace("12.500", "12,500"), (question, note)


def stamped(tmp, service):
    out = run(tmp, "sign", [text_pdf(tmp / "a.pdf")], cert="self", signer="Ana", stamp=service)[0][0]
    note = run(tmp, "verify_signatures", [out])[1]
    assert "con sello de tiempo" in note and "ÍNTEGRA" in note, note


def t_stamp_digicert(tmp):
    stamped(tmp, "digicert")


def t_stamp_freetsa(tmp):
    stamped(tmp, "freetsa")


def one(name):
    start = time.time()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        try:
            globals()[name](Path(tmp))
            return name, time.time() - start, ""
        except BaseException:
            return name, time.time() - start, traceback.format_exc()


if __name__ == "__main__":
    extra = {"t_online", "t_verapdf", "t_ai", "t_ask", "t_stamp_digicert", "t_stamp_freetsa"}  # These need downloads the first time.
    chosen = [a for a in sys.argv[1:] if a.startswith("t_")]
    names = chosen or [n for n in list(globals()) if n.startswith("t_") and (n not in extra or "--online" in sys.argv)]
    failed, heavy = 0, {"t_ai", "t_ask"}  # Two language models at once do not fit in memory; the app never does it either.
    for size, group in ((4, [n for n in names if n not in heavy]), (1, [n for n in names if n in heavy])):
        with ProcessPoolExecutor(size) as pool:
            for job in as_completed([pool.submit(one, n) for n in group]):
                name, seconds, error = job.result()
                failed += bool(error)
                print(f"{'FALLA' if error else 'ok':6}{name:20}{seconds:5.1f} s", error[-1500:], flush=True)
    print(f"{len(names) - failed} de {len(names)} correctas")
    sys.exit(bool(failed))
