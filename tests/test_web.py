"""Checks the web version (docs/) in a hidden Chrome or Edge. Needs internet for its libraries.

Usage: python tests/test_web.py [t_name ...]
"""
import asyncio
import base64
import io
import json
import socket
import subprocess
import sys
import tempfile
import time
import traceback
import zipfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

HERE = Path(__file__).parent
chosen, sys.argv = sys.argv[1:], sys.argv[:1]
sys.path[:0] = [str(HERE), str(HERE.parent)]
import aiohttp
import psutil
import pymupdf

import engine
import test_ui
from test_engine import item, run, scan_png, text_pdf

with socket.socket() as free:
    free.bind(("127.0.0.1", 0))
    DEBUG = free.getsockname()[1]
KEEP = Path(chosen.pop()) if chosen and not chosen[-1].startswith("t_") else None  # A folder to look at some results.


class Site(SimpleHTTPRequestHandler):
    """Serves docs/ under /pliego/, like GitHub, and the test files under /t/."""

    def __init__(self, *args, files, **kw):
        self.files = files
        super().__init__(*args, **kw)

    missing = None

    def translate_path(self, path):
        path = path.split("?")[0].split("#")[0]
        if self.missing and self.missing in path:
            return str(HERE / "missing")
        for prefix, folder in (("/pliego/", HERE.parent / "docs"), ("/t/", self.files)):
            if path.startswith(prefix):
                found = folder / path[len(prefix):]
                return str(found / "index.html" if found.is_dir() else found)
        return str(HERE / "missing")

    def log_message(self, *_):
        pass


class Page(test_ui.Page):
    async def upload(self, *names):
        return await self.js("(async()=>{const r=[];for(const n of %s){const b=await (await fetch('/t/'+n,{cache:'no-store'})).blob(),d=new FormData();"
                             "d.append('file',new File([b],n));r.push(await (await fetch('/api/files',{method:'POST',body:d})).json())}return r})()" % json.dumps(names))

    async def run(self, tool, *names, seconds=100, expect=None, more=(), **options):
        """Returns ([(name, bytes)], note)."""
        ids = [f["id"] for f in await self.upload(*names)]
        body = {"steps": [{"tool": tool, "options": options}, *more], "files": ids}
        job = await self.js("(async()=>(await fetch('/api/run',{method:'POST',body:%s})).json())()" % json.dumps(json.dumps(body)))
        assert "job" in job, job
        end = time.time() + seconds
        while (state := await self.js(f"(async()=>(await fetch('/api/jobs/{job['job']}')).json())()"))["state"] == "running":
            assert time.time() < end, f"{tool}: {state}"
            await asyncio.sleep(.1)
        if expect:
            assert expect in state.get("detail", ""), state
            return
        assert state["state"] == "done", state
        return [(f["name"], await self.bytes(f"/api/files/{f['id']}/download")) for f in state["files"]], state["note"]

    async def bytes(self, address):
        """The file that a click on this download link saves."""
        return base64.b64decode(await self.js("""(async () => {
            const made = new Map(), create = URL.createObjectURL, click = HTMLAnchorElement.prototype.click;
            let blob;
            URL.createObjectURL = b => { const url = create.call(URL, b); made.set(url, b); return url; };
            HTMLAnchorElement.prototype.click = function () { blob = made.get(this.href); };
            const a = document.createElement('a');
            a.href = %s;
            document.body.append(a);
            a.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true}));
            for (let i = 0; i < 600 && !blob; i++) await new Promise(r => setTimeout(r, 50));
            a.remove(); URL.createObjectURL = create; HTMLAnchorElement.prototype.click = click;
            return new Promise(done => { const r = new FileReader(); r.onload = () => done(r.result.split(',')[1]); r.readAsDataURL(blob); });
        })()""" % json.dumps(address)))

    async def result(self):
        await self.wait("document.querySelector('.result h2')||document.querySelector('.result .error')", 100)
        assert not await self.js("document.querySelector('.result .error')?.textContent")
        return await self.bytes(await self.js("document.querySelector('.result .files a').getAttribute('href')"))


def pdf(data):
    return pymupdf.open(stream=data, filetype="pdf")


def text(data):
    with pdf(data) as d:
        return "\n".join(p.get_text() for p in d)


def count(data):
    with pdf(data) as d:
        return d.page_count


async def t_order(p, tmp):
    text_pdf(tmp / "a.pdf"), text_pdf(tmp / "b.pdf", 2)
    first = lambda r: r[0][0][1]
    assert count(first(await p.run("merge", "a.pdf", "b.pdf"))) == 5
    assert [count(d) for _, d in (await p.run("split", "a.pdf", ranges="1-2,3"))[0]] == [2, 1]
    assert "numero 3" in text(first(await p.run("extract_pages", "a.pdf", pages="3")))
    assert count(first(await p.run("remove_pages", "a.pdf", pages="2-"))) == 1
    assert count(first(await p.run("organize", "a.pdf", plan=[{"f": 0, "p": 1, "rot": 90}, {"blank": True}]))) == 2
    assert pdf(first(await p.run("rotate", "a.pdf", pages="2")))[1].rotation == 90
    assert pdf(first(await p.run("bookmarks", "a.pdf", rows=[{"level": 1, "title": "Nuevo", "page": 1}]))).get_toc()[0][1] == "Nuevo"
    assert (await p.run("rename", "a.pdf", template="{titulo}"))[0][0][0].startswith("Informe anual")
    await p.run("extract_pages", "a.pdf", pages="9", expect="se sale del documento")


async def t_improve(p, tmp):
    text_pdf(tmp / "a.pdf")
    scan_png(tmp)
    with pymupdf.open() as d:
        page = d.new_page()
        page.insert_image(page.rect, filename=tmp / "scan.png")
        d.save(tmp / "scan.pdf")
    got, _ = await p.run("compress", "a.pdf", level="high")
    assert "Informe" in text(got[0][1])
    (tmp / "broken.pdf").write_bytes((tmp / "a.pdf").read_bytes()[:-300])
    assert "Informe" in text((await p.run("repair", "broken.pdf"))[0][0][1])
    (tmp / "bad.pdf").write_bytes(b"nothing here")
    await p.run("repair", "bad.pdf", expect="demasiado dañado")
    got, _ = await p.run("ocr", "scan.pdf", txt=True)
    print("OCR:", " | ".join(text(got[0][1]).split("\n")[:2]))
    assert "Informe anual" in text(got[0][1]) and "energía" in got[1][1].decode()
    # A flow: the second step needs the text that the first one recognises.
    got, _ = await p.run("ocr", "scan.pdf", more=[{"tool": "summarize", "options": {}}])
    assert "energía" in got[0][1].decode()


async def t_to_pdf(p, tmp):
    import docx
    import openpyxl
    from pptx import Presentation
    from pptx.util import Pt
    scan_png(tmp)
    d = docx.Document()
    d.add_heading("Título propio")
    d.add_paragraph("Año de la cigüeña")
    d.add_picture(str(tmp / "scan.png"), width=docx.shared.Cm(5))
    d.add_table(2, 2).cell(1, 1).text = "celda"
    d.save(tmp / "w.docx")
    got = (await p.run("word_to_pdf", "w.docx"))[0][0][1]
    assert "Título propio" in text(got) and "cigüeña" in text(got) and "celda" in text(got) and pdf(got)[0].get_images()
    book = openpyxl.Workbook()
    sheet = book.active
    for r in range(1, 90):
        sheet.append([r, f"Artículo número {r}", 1234.5 * r, "Una nota bastante larga para que haya que partirla en varias líneas de la celda"])
    sheet["A1"].fill = openpyxl.styles.PatternFill("solid", fgColor="FFFFCC00")
    sheet.merge_cells("A2:B2")
    book.save(tmp / "x.xlsx")
    got = (await p.run("excel_to_pdf", "x.xlsx"))[0][0][1]
    (tmp / "excel.pdf").write_bytes(got)
    if KEEP:
        (KEEP / "excel.pdf").write_bytes(got)
    assert "Artículo número 89" in text(got) and count(got) > 1
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide.shapes.add_textbox(Pt(50), Pt(50), Pt(400), Pt(60)).text_frame.text = "Diapositiva española"
    slide.shapes.add_picture(str(tmp / "scan.png"), Pt(50), Pt(150), Pt(200))
    deck.save(tmp / "p.pptx")
    if KEEP:
        (KEEP / "word.pdf").write_bytes((await p.run("word_to_pdf", "w.docx"))[0][0][1])
    got = (await p.run("ppt_to_pdf", "p.pptx"))[0][0][1]
    if KEEP:
        (KEEP / "ppt.pdf").write_bytes(got)
    assert "Diapositiva española" in text(got) and pdf(got)[0].get_images()
    assert count((await p.run("image_to_pdf", "scan.png", "scan.png"))[0][0][1]) == 2
    assert "Informe" in text((await p.run("scan_to_pdf", "scan.png"))[0][0][1])


async def t_from_pdf(p, tmp):
    import docx
    import openpyxl
    from pptx import Presentation
    text_pdf(tmp / "a.pdf")
    got = (await p.run("pdf_to_word", "a.pdf"))[0][0]
    assert got[0] == "a.docx" and any("Informe" in x.text for x in docx.Document(io.BytesIO(got[1])).paragraphs)
    book = openpyxl.load_workbook(io.BytesIO((await p.run("pdf_to_excel", "a.pdf"))[0][0][1]))
    assert any("Informe" in str(c.value) for row in book.worksheets[0] for c in row)
    assert len(Presentation(io.BytesIO((await p.run("pdf_to_ppt", "a.pdf"))[0][0][1])).slides) == 3
    assert len((await p.run("pdf_to_image", "a.pdf", format="png", dpi="96"))[0]) == 3
    assert "Informe" in (await p.run("pdf_to_text", "a.pdf"))[0][0][1].decode()
    assert "Informe" in (await p.run("pdf_to_text", "a.pdf", format="md"))[0][0][1].decode()
    got = (await p.run("pdf_to_pdfa", "a.pdf"))[0][0][1]
    (tmp / "pdfa.pdf").write_bytes(got)
    with pdf(got) as d:
        assert "<pdfaid:part>2" in d.get_xml_metadata()
    try:
        report = engine.run([("check_pdfa", {})], [(tmp / "pdfa.pdf", "pdfa.pdf")], tmp / "check")[1]
    except engine.UserError as e:
        report = f"(sin comprobar: {e})"
    print("veraPDF:", report)
    assert "no cumple" not in report


async def t_libraries(p, tmp):
    """OpenCV, Pillow and MuPDF bring the same image formats: they must not disturb each other in any order."""
    from PIL import Image
    scan_png(tmp)
    sheet = Image.open(tmp / "scan.png").convert("RGB")
    sheet.save(tmp / "p.jpg", progressive=True)
    sheet.resize((600, 850)).save(tmp / "p.webp")
    sheet.convert("1").save(tmp / "p.tif", compression="group4")
    text_pdf(tmp / "a.pdf")
    with pymupdf.open(tmp / "a.pdf") as d:
        d[0].insert_image((60, 320, 400, 800), filename=tmp / "p.jpg")
        d.save(tmp / "photo.pdf")
    steps = {
        "images": lambda: p.run("image_to_pdf", "p.jpg", "p.webp", "p.tif", "scan.png"),
        "scan": lambda: p.run("scan_to_pdf", "p.jpg", "p.webp", ocr=False),
        "word": lambda: p.run("pdf_to_word", "photo.pdf"),
        "compare": lambda: p.run("compare", "a.pdf", "photo.pdf", mode="visual"),
        "compress": lambda: p.run("compress", "photo.pdf", level="high"),
        "jpeg": lambda: p.run("pdf_to_image", "photo.pdf", format="jpg")}
    for order in ("scan images compress jpeg word", "compare images scan word", "word scan images jpeg compress"):
        await p.js("window.old=true")
        await p.cmd("Page.reload")
        await p.wait("!window.old&&document.querySelectorAll('.choices button').length>30")
        for name in order.split():
            got, _ = await steps[name]()
            assert got and got[0][1], (order, name)
            if name in ("images", "scan", "compress"):
                assert min(pdf(got[0][1])[0].get_pixmap(dpi=60).samples) < 160, (order, name)


async def t_retry(p, tmp):
    """A failed download is explained, and repeating the operation is enough once the connection is back."""
    text_pdf(tmp / "a.pdf")
    Site.missing = "engine.zip"
    try:
        await p.js("window.old=true")
        await p.cmd("Network.clearBrowserCache")
        await p.cmd("Page.reload")
        await p.wait("!window.old&&document.querySelectorAll('.choices button').length>30")
        await p.run("rotate", "a.pdf", expect="Revisa tu conexión")
    finally:
        Site.missing = None
    assert count((await p.run("rotate", "a.pdf"))[0][0][1]) == 3


async def t_edit(p, tmp):
    text_pdf(tmp / "a.pdf"), text_pdf(tmp / "b.pdf", changed=True)
    scan_png(tmp)
    first = lambda r: r[0][0][1]
    got = first(await p.run("edit", "a.pdf", items=[item("rect"), item("text", text="Añadido ñ €", size=14)]))
    assert "Añadido ñ €" in text(got)
    form = run(tmp, "forms", [tmp / "a.pdf"], items=[item("field_text", name="Nombre")])[0][0]
    form.replace(tmp / "form.pdf")
    assert any(w.field_name == "Otro" for w in pdf(first(await p.run("forms", "a.pdf", items=[item("field_text", name="Otro")])))[0].widgets())
    (tmp / "d.csv").write_text("Nombre\nAna\nLuis\n", encoding="utf-8")
    names = [n for n, _ in (await p.run("fill_batch", "form.pdf", "d.csv", name="Alta {Nombre}"))[0]]
    assert names == ["Alta Ana.pdf", "Alta Luis.pdf"], names
    assert "BORRADOR" in text(first(await p.run("watermark", "a.pdf", angle=0)))
    logo = (await p.upload("scan.png"))[0]["id"]
    assert pdf(first(await p.run("watermark", "a.pdf", kind="image", image=logo)))[0].get_images()
    assert "Página 2 de 3" in text(first(await p.run("page_numbers", "a.pdf", template="Página {n} de {total}")))
    assert pdf(first(await p.run("crop", "a.pdf", box={"page": 0, "x": .1, "y": .1, "w": .5, "h": .5})))[0].rect.width < 400
    assert "producción" in first(await p.run("summarize", "a.pdf")).decode()
    for mode in ("text", "visual"):
        assert "igual" not in (await p.run("compare", "a.pdf", "b.pdf", mode=mode))[1].lower()


async def t_protect(p, tmp):
    text_pdf(tmp / "a.pdf")
    first = lambda r: r[0][0][1]
    got = first(await p.run("protect", "a.pdf", password="clave-1"))
    (tmp / "locked.pdf").write_bytes(got)
    with pdf(got) as d:
        assert d.needs_pass and d.authenticate("clave-1") == 2 and not d.permissions & pymupdf.PDF_PERM_COPY and d.permissions & pymupdf.PDF_PERM_PRINT
        assert "AES" in d.metadata["encryption"] and "256" in d.metadata["encryption"]
    await p.run("unlock", "locked.pdf", password="otra", expect="no es correcta")
    assert "Informe" in text(first(await p.run("unlock", "locked.pdf", password="clave-1")))
    got = first(await p.run("redact", "a.pdf", terms="anual", email=True))
    assert "anual" not in text(got) and "ana@" not in text(got) and b"ana@ejemplo" not in got
    with pymupdf.open(tmp / "a.pdf") as d:
        d.set_metadata({"author": "Persona Secreta", "title": "Oculto"})
        d.embfile_add("adjunto.txt", b"contenido adjunto")
        d[0].add_text_annot((50, 50), "comentario oculto")
        x = d.get_new_xref()
        d.update_object(x, "<</S/JavaScript/JS(app.alert\\(1\\))>>")
        d.xref_set_key(d.pdf_catalog(), "OpenAction", f"{x} 0 R")
        d.save(tmp / "hidden.pdf")
    got, note = await p.run("clean_hidden", "hidden.pdf")
    print(note)
    with pdf(got[0][1]) as d:
        assert not d.metadata["author"] and not d.embfile_count() and not list(d[0].annots()) and "Informe" in d[0].get_text()
        everything = b"".join(d.xref_object(i).encode() + (d.xref_stream(i) or b"") for i in range(1, d.xref_length()))
    assert not any(w in everything for w in (b"Secreta", b"adjunto", b"comentario", b"app.alert")), everything[:300]
    assert "1 archivos adjuntos" in note and "1 programas" in note and "1 comentarios" in note
    scan_png(tmp)
    from PIL import Image
    exif = Image.Exif()
    exif[271] = "CamaraSecreta"
    Image.open(tmp / "scan.png").convert("RGB").save(tmp / "foto.jpg", exif=exif)
    with pymupdf.open() as d:
        page = d.new_page()
        page.insert_image(page.rect, filename=tmp / "foto.jpg")
        d.save(tmp / "foto.pdf")
    assert b"CamaraSecreta" in (tmp / "foto.pdf").read_bytes()
    got, note = await p.run("clean_hidden", "foto.pdf")
    assert b"CamaraSecreta" not in got[0][1] and "1 fotos" in note, note
    assert min(pdf(got[0][1])[0].get_pixmap().samples) < 100, "the photo is gone"


async def t_sign(p, tmp):
    text_pdf(tmp / "a.pdf")
    got = (await p.run("sign", "a.pdf", cert="self", signer="Ana Núñez"))[0][0][1]
    (tmp / "signed.pdf").write_bytes(got)
    note = (await p.run("verify_signatures", "signed.pdf"))[1]
    assert "Ana Núñez" in note and "ÍNTEGRA" in note and "sin acreditar" in note, note
    desktop = await asyncio.to_thread(run, tmp, "verify_signatures", [tmp / "signed.pdf"])  # It needs its own event loop.
    assert "ÍNTEGRA" in desktop[1], desktop
    with pymupdf.open(tmp / "signed.pdf") as d:
        d[0].insert_text((60, 500), "Cambio posterior")
        d.saveIncr()
    (tmp / "changed.pdf").write_bytes((tmp / "signed.pdf").read_bytes())
    note = (await p.run("verify_signatures", "changed.pdf"))[1]
    assert "MODIFICADO" in note, note
    (tmp / "c.p12").write_bytes(engine.self_signed("Luis"))
    cert = (await p.upload("c.p12"))[0]["id"]
    assert b"ByteRange" in (await p.run("sign", "a.pdf", cert="p12", p12=cert))[0][0][1]
    await p.run("sign", "a.pdf", cert="p12", p12=cert, password="mala", expect="certificado")


async def t_interface(p, tmp):
    """The same steps as the desktop interface: preview, editor, cancelling and flows."""
    scan_png(tmp)
    assert await p.js("document.querySelectorAll('.choices button').length") == 36
    # Without a job on screen, the page says that it is still loading the engine.
    await p.js("window.old=true")
    await p.cmd("Page.reload")
    await p.wait("!window.old&&document.querySelectorAll('.choices button').length>30")
    await p.go("edit")
    await p.files(text_pdf(tmp / "a.pdf"))
    await p.wait("document.querySelector('#waiting:not([hidden])')?.textContent.includes('Preparando')")
    await p.wait("document.querySelector('.stage img')?.naturalWidth&&document.querySelector('#waiting').hidden")
    await p.go("")
    await test_ui.chain_and_cancel(p, tmp)
    await test_ui.preview(p, tmp)
    with pymupdf.open(text_pdf(tmp / "scan.pdf", 1)):
        pass
    await test_ui.editing(p, tmp)
    # Several results in a ZIP.
    await p.go("split")
    await p.files(tmp / "a.pdf")
    await p.field("Dividir por", "every")
    await p.click("Dividir")
    await p.result()
    data = await p.bytes(await p.js("document.querySelector('.result a.go').getAttribute('href')"))
    assert len(zipfile.ZipFile(io.BytesIO(data)).namelist()) == 3
    # Documents cannot be sent anywhere: the page's policy blocks other addresses, also from the worker.
    blocked = "fetch('https://example.com/').then(()=>'open',()=>'blocked')"
    assert await p.js(blocked) == "blocked"
    assert await p.js("new Promise(d=>{const w=new Worker(URL.createObjectURL(new Blob([%s])));w.onmessage=e=>d(e.data)})"
                      % json.dumps(f"{blocked}.then(postMessage)")) == "blocked"
    await p.cmd("Emulation.setDeviceMetricsOverride", width=375, height=800, deviceScaleFactor=1, mobile=True)
    for place in ("sign", "flujos", ""):
        await p.go(place)
        assert await p.js("document.documentElement.scrollWidth") <= 375, place


async def main():
    tests = [f for n, f in globals().items() if n.startswith("t_") and (not chosen or n in chosen)]
    failed = 0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        tmp = Path(folder)
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Site, files=tmp))
        Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/pliego/"
        browser = subprocess.Popen([engine.chromium(), "--headless=new", f"--user-data-dir={tmp / 'profile'}", f"--remote-debugging-port={DEBUG}",
                                    "--no-first-run", "--window-size=1280,900", "about:blank"], stderr=subprocess.DEVNULL)
        try:
            async with aiohttp.ClientSession() as http:
                for _ in range(100):
                    try:
                        tabs = await (await http.get(f"http://127.0.0.1:{DEBUG}/json")).json()
                        break
                    except aiohttp.ClientError:
                        await asyncio.sleep(.3)
                p = Page(http, await http.ws_connect(next(t for t in tabs if t["type"] == "page")["webSocketDebuggerUrl"], max_msg_size=0))
                for domain in ("Runtime", "Page"):
                    await p.cmd(f"{domain}.enable")
                await p.cmd("Page.setInterceptFileChooserDialog", enabled=True)
                await p.cmd("Page.navigate", url=url)
                await p.wait("document.querySelectorAll('.choices button').length>30")
                for test in tests:
                    start = time.time()
                    try:
                        await test(p, tmp)
                        print(f"ok    {test.__name__:20}{time.time() - start:5.1f} s", flush=True)
                    except Exception:
                        failed += 1
                        print(f"FALLA {test.__name__}\n{traceback.format_exc()[-1500:]}", flush=True)
                        print("\n".join(p.logs[-3:])[-1800:], flush=True)
                if p.errors:
                    failed += 1
                    print("Errores de consola:", p.errors[:4])
        finally:
            for child in [*psutil.Process(browser.pid).children(recursive=True), browser]:
                child.kill()
            server.shutdown()
    print(f"{len(tests) - failed} de {len(tests)} correctas")
    sys.exit(bool(failed))


if __name__ == "__main__":
    asyncio.run(main())
