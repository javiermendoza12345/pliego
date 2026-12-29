"""Drives the interface in a hidden Chrome or Edge. Usage: python tests/test_ui.py [folder for screenshots]"""
import asyncio
import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import aiohttp
import psutil
import pymupdf
from PIL import Image

import engine
from test_engine import item, run, scan_png, text_pdf

PORT, DEBUG = 8798, 9333
SHOTS = Path(sys.argv[1]) if len(sys.argv) > 1 else None
URL = f"http://127.0.0.1:{PORT}"


class Page:
    """A very small client of the browser's debugging protocol."""

    def __init__(self, session, socket):
        self.http, self.ws, self.n, self.errors, self.dialogs, self.accept = session, socket, 0, [], [], True
        self.logs = []

    async def cmd(self, method, **params):
        self.n += 1
        mine = self.n
        await self.ws.send_json({"id": mine, "method": method, "params": params})
        while True:
            d = json.loads((await asyncio.wait_for(self.ws.receive(), 60)).data)
            if d.get("method") == "Runtime.exceptionThrown" or (
                    d.get("method") == "Runtime.consoleAPICalled" and d["params"]["type"] == "error"):
                self.errors.append(str(d["params"])[:400])
            if d.get("method") == "Runtime.consoleAPICalled" and d["params"]["type"] == "warning":
                self.logs.append(str(d["params"]["args"][0].get("value")))
            if d.get("method") == "Page.javascriptDialogOpening":
                self.dialogs.append(d["params"]["message"] or d["params"]["type"])
                self.n += 1
                await self.ws.send_json({"id": self.n, "method": "Page.handleJavaScriptDialog", "params": {"accept": self.accept}})
            if d.get("id") == mine:
                assert "error" not in d, d
                return d["result"]

    async def js(self, code):
        r = await self.cmd("Runtime.evaluate", expression=code, awaitPromise=True, returnByValue=True)
        assert "exceptionDetails" not in r, r["exceptionDetails"]
        return r["result"].get("value")

    async def wait(self, code, seconds=40):
        end = time.time() + seconds
        while time.time() < end:
            try:
                value = await self.js(f"(()=>{{const v=({code});return v instanceof Element?true:v}})()")
            except AssertionError as e:
                if "navigated" not in str(e):  # The page was just being reloaded.
                    raise
                value = None
            if value:
                return value
            await asyncio.sleep(.1)
        await self.shot("fallo")
        raise AssertionError(f"timed out: {code}")

    async def shot(self, name):
        if SHOTS:
            await asyncio.sleep(.4)
            (SHOTS / f"ui_{name}.png").write_bytes(base64.b64decode((await self.cmd("Page.captureScreenshot"))["data"]))

    async def click(self, label, inside="document"):
        await self.js(f"(()=>{{const b=[...{inside}.querySelectorAll('button')].find(b=>b.textContent.trim()==={json.dumps(label)}"
                      f"&&!b.disabled);if(!b)throw Error('no button '+{json.dumps(label)});b.click()}})()")

    async def files(self, *paths):
        before = await self.js("document.querySelectorAll('main .files li').length")
        await self.click("Elegir archivos")
        root = await self.cmd("DOM.getDocument")
        node = await self.cmd("DOM.querySelector", nodeId=root["root"]["nodeId"], selector="#picker")
        await self.cmd("DOM.setFileInputFiles", nodeId=node["nodeId"], files=[str(p) for p in paths])
        await self.wait(f"document.querySelectorAll('main .files li').length==={before + len(paths)}")

    async def go(self, place):
        await self.js(f"location.hash='{place}'")
        await asyncio.sleep(.3)

    async def key(self, key, code=0, ctrl=False):
        # Modifier 2 is Ctrl.
        for kind in ("rawKeyDown", "keyUp"):
            await self.cmd("Input.dispatchKeyEvent", type=kind, key=key, code=key, windowsVirtualKeyCode=code, modifiers=2 * ctrl)

    async def drag(self, x0, y0, x1, y1, on=".stage"):
        """Coordinates are fractions of the element."""
        await self.js(f"document.querySelector('{on}').scrollIntoView({{block:'start'}})")
        x, y, w, hh = await self.js(f"(()=>{{const r=document.querySelector('{on}').getBoundingClientRect();return [r.x,r.y,r.width,r.height]}})()")
        for kind, a, b in (("mousePressed", x0, y0), ("mouseMoved", (x0 + x1) / 2, (y0 + y1) / 2), ("mouseMoved", x1, y1), ("mouseReleased", x1, y1)):
            await self.cmd("Input.dispatchMouseEvent", type=kind, x=x + a * w, y=y + b * hh, button="left", buttons=1, clickCount=1)

    async def field(self, label, value):
        await self.js(f"(()=>{{const l=[...document.querySelectorAll('.side label')].find(l=>l.textContent==={json.dumps(label)});"
                      f"const i=document.getElementById(l.htmlFor);i.value={json.dumps(value)};i.dispatchEvent(new Event('change'))}})()")

    async def result(self):
        """Wait for a result and return the first file."""
        await self.wait("document.querySelector('.result h2')||document.querySelector('.result .error')", 60)
        assert not await self.js("document.querySelector('.result .error')?.textContent")
        link = await self.js("document.querySelector('.result .files a').getAttribute('href')")
        return await (await self.http.get(URL + link)).read()


ITEMS = "document.querySelectorAll('.stage .item').length"


async def chain_and_cancel(p, tmp):
    a = text_pdf(tmp / "a.pdf")
    await p.go("rotate")
    await p.files(a)
    await p.click("Girar")
    await p.result()
    await p.click("Comprimir")
    await p.wait("location.hash==='#compress'&&document.querySelectorAll('main .files li').length===1")
    await p.field("Compresión", "target")
    assert await p.js("[...document.querySelectorAll('.side .field')].some(f=>!f.hidden&&f.textContent.includes('Tamaño máximo'))")
    await p.click("Comprimir")
    await p.result()
    slow = pymupdf.open()
    for _ in range(40):
        page = slow.new_page()
        page.insert_image(page.rect, filename=tmp / "scan.png")
    slow.save(tmp / "slow.pdf")
    await p.go("ocr")
    await p.files(tmp / "slow.pdf")
    await p.click("Reconocer texto (OCR)")
    await p.wait("document.querySelector('.running')?.textContent.includes('Página')")
    await p.click("Cancelar")
    await p.wait("document.querySelector('.plain')?.textContent.includes('cancelado')")


async def preview(p, tmp):
    await p.go("page_numbers")
    await p.files(tmp / "a.pdf")
    await p.click("Numerar páginas")
    await p.result()
    await p.wait("document.querySelectorAll('.strip img').length===3")
    await p.shot("resultado")
    await p.js("document.querySelectorAll('.strip button')[1].click()")
    await p.wait("document.querySelector('dialog .sheetview')?.naturalWidth")

    async def seen():
        await p.wait("document.querySelector('dialog .sheetview')?.naturalWidth")
        return await p.js("document.querySelector('dialog .tools span').textContent+'|'+document.querySelector('dialog .sheetview').getAttribute('src').split('?')[0]")
    first = await seen()
    assert first.startswith("Página 2 de 3|"), first
    await p.shot("vista")
    await p.click("Ver original")
    await p.wait("document.querySelector('dialog [aria-pressed=true]')")
    await asyncio.sleep(.4)
    await p.wait("document.querySelector('dialog .sheetview')?.naturalWidth")
    assert (await seen()).startswith("Página 2 de 3|") and await seen() != first
    await p.key("ArrowRight", 39)
    assert (await seen()).startswith("Página 3 de 3|")
    assert await p.js("[...document.querySelectorAll('dialog button')].find(b=>b.textContent==='Siguiente').disabled")
    await p.click("Cerrar", "document.querySelector('dialog')")
    await p.go("protect")
    await p.files(tmp / "a.pdf")
    await p.field("Contraseña", "clave-1")
    await p.click("Poner contraseña")
    await p.result()
    await p.click("Ver")
    await p.wait("document.querySelector('dialog .plain')?.textContent.includes('pide su contraseña')")
    await p.click("Cerrar", "document.querySelector('dialog')")


async def editing(p, tmp):
    await p.go("edit")
    await p.files(tmp / "a.pdf")
    await p.wait("document.querySelector('.stage img')")
    await p.click("Rectángulo")
    await p.drag(.2, .5, .4, .6)
    await p.click("Elipse")
    await p.drag(.5, .5, .7, .6)
    assert await p.js(ITEMS) == 2
    await p.key("z", 90, ctrl=True)
    assert await p.js(ITEMS) == 1
    await p.key("y", 89, ctrl=True)
    assert await p.js(ITEMS) == 2
    # Move with the mouse and the keyboard, then undo each step.
    left = lambda: p.js("Math.round(parseFloat(document.querySelectorAll('.stage .item')[1].style.left)*10)")
    await p.click("Mover")
    start = await left()
    await p.drag(.6, .55, .7, .55)
    moved = await left()
    assert moved > start + 200, (start, moved)
    await p.key("ArrowRight", 39)
    assert await left() > moved
    await p.key("z", 90, ctrl=True)
    assert await left() == moved
    await p.key("z", 90, ctrl=True)
    assert await left() == start
    # Undo reaches back to the page where the change was made.
    await p.click("Siguiente")
    await p.click("Línea")
    await p.drag(.2, .2, .5, .3)
    await p.click("Anterior")
    await p.key("z", 90, ctrl=True)
    await p.wait("document.querySelector('.pager,.work')?.textContent.includes('Página 2 de 3')")
    assert await p.js(ITEMS) == 0
    await p.click("Anterior")
    # Changed text is found again after undoing.
    await p.click("Cambiar texto")
    await p.wait("document.querySelectorAll('.stage .line').length>3")
    line = "document.querySelectorAll('.stage .line')[0].dispatchEvent(new PointerEvent('pointerdown',{bubbles:true}))"
    await p.js(line)
    await p.js("(()=>{const t=document.querySelector('.tools textarea');t.value='Informe cambiado';t.dispatchEvent(new Event('input'))})()")
    await p.click("Mover")
    assert await p.js(ITEMS) == 3
    await p.click("Deshacer")
    await p.click("Rehacer")
    await p.click("Cambiar texto")
    await p.js(line)
    assert await p.js(ITEMS) == 3 and await p.js("document.querySelector('.tools textarea').value") == "Informe cambiado"
    await p.click("Mover")
    await p.drag(.6, .55, .6, .55)
    await p.key("Delete", 46)
    assert await p.js(ITEMS) == 2
    await p.shot("editor")
    # Unsaved work: leaving asks first; adding another file keeps it.
    p.accept, p.dialogs = False, []
    await p.go("compress")
    assert await p.js("location.hash") == "#edit" and await p.js(ITEMS) == 2 and "sin guardar" in p.dialogs[0], p.dialogs
    await p.files(tmp / "scan.pdf")
    assert await p.js(ITEMS) == 2 and "primer archivo" in await p.js("document.querySelector('main').textContent")
    await p.js("document.querySelector('[aria-label=\"Quitar a.pdf\"]').click()")
    assert await p.js("document.querySelectorAll('main .files li').length") == 2 and len(p.dialogs) == 2 and await p.js(ITEMS) == 2
    p.accept = True
    await p.click("Guardar cambios")
    data = await p.result()
    with pymupdf.open(stream=data) as d:
        assert "Informe cambiado" in d[0].get_text() and len(d[0].get_drawings()) == 1
    p.dialogs = []
    await p.go("compress")
    assert await p.js("location.hash") == "#compress" and not p.dialogs, p.dialogs
    # The browser's own warning when closing.
    await p.go("organize")
    await p.files(tmp / "a.pdf")
    await p.wait("document.querySelectorAll('.sheet').length===3")
    await p.click("Invertir orden")
    await p.cmd("Page.reload")
    await p.wait("document.querySelector('.drop')")
    assert p.dialogs == ["beforeunload"], p.dialogs


async def signature(p, tmp):
    await p.go("sign")
    await p.files(tmp / "a.pdf")
    await p.wait("document.querySelector('.stage img')")
    await p.click("Añadir firma")
    await p.wait("document.querySelector('dialog .pad')")
    await p.drag(.2, .3, .6, .7, "dialog .pad")
    await p.js("document.querySelector('#keep-signature').click()")
    await p.click("Usar esta firma")
    await p.wait("!document.querySelector('dialog')")
    await p.drag(.5, .6, .5, .6)
    assert await p.js(ITEMS) == 1
    await p.click("Añadir firma")
    await p.wait("document.querySelector('.saved img')")
    await p.shot("firma")
    await p.js("document.querySelector('.saved button').click()")
    await p.drag(.2, .6, .2, .6)
    assert await p.js(ITEMS) == 2
    await p.field("Certificado digital", "self")
    assert await p.js("[...document.querySelectorAll('.side .field')].some(f=>!f.hidden&&f.textContent.includes('Sello de tiempo'))")
    await p.field("Nombre del firmante", "Ana Núñez")
    await p.click("Firmar")
    data = await p.result()
    with pymupdf.open(stream=data) as d:
        assert len(d[0].get_images()) >= 1
    await p.js("(()=>{const s=document.querySelector('.next select');s.value='verify_signatures';s.dispatchEvent(new Event('change'))})()")
    if await p.js("location.hash") != "#verify_signatures":
        await p.click("Verificar firmas")
    await p.wait("location.hash==='#verify_signatures'&&document.querySelectorAll('main .files li').length===1")
    await p.click("Verificar firmas")
    await p.result()
    assert "ÍNTEGRA" in await p.js("document.querySelector('.note').textContent")
    await p.shot("verificar")
    await p.go("ajustes")
    await p.wait("document.querySelector('.saved img')")
    await p.js("document.querySelector('#set-menu').click()")
    await p.wait("document.querySelector('#toast').textContent==='Cambio guardado.'")
    assert await p.js("document.querySelector('#set-menu').checked&&!document.querySelector('#set-autostart').checked")
    await p.shot("ajustes")
    await p.js("document.querySelector('.saved .icon').click()")
    await p.wait("!document.querySelector('.saved')")


async def batch(p, tmp):
    form = run(tmp, "forms", [tmp / "a.pdf"], items=[item("field_text", name="Nombre")])[0][0]
    (tmp / "datos.csv").write_text("Nombre\nAna\nLuis\n", encoding="utf-8")
    await p.go("fill_batch")
    await p.files(form, tmp / "datos.csv")
    await p.field("Nombre de cada PDF", "Alta {Nombre}")
    await p.click("Rellenar en lote")
    await p.result()
    names = await p.js("[...document.querySelectorAll('.result .files b')].map(b=>b.textContent)")
    assert names == ["Alta Ana.pdf", "Alta Luis.pdf"], names
    # Files sent from the Explorer menu open in their tool.
    sent = [await (await p.http.post(URL + "/api/inbox", json={"tool": "merge", "path": str(tmp / n)})).json() for n in ("scan.pdf", "a.pdf")]
    await p.go("merge/" + sent[0]["inbox"])
    await p.wait("document.querySelectorAll('main .files li').length===2")
    assert await p.js("document.querySelector('main .files b').textContent") == "a.pdf"
    await p.click("Unir")
    with pymupdf.open(stream=await p.result()) as d:
        assert d.page_count == 4


async def bookmarks_and_camera(p, tmp):
    await p.go("bookmarks")
    await p.files(tmp / "a.pdf")
    await p.wait("document.querySelectorAll('.outline li').length===2")
    await p.click("Añadir marcador")
    await p.js("(()=>{const l=document.querySelectorAll('.outline li')[2].querySelectorAll('input');l[0].value='Tercero';l[0].dispatchEvent(new Event('input'));"
               "l[1].value=3;l[1].dispatchEvent(new Event('input'))})()")
    await p.js("document.querySelectorAll('.outline li')[2].querySelector('[aria-label=\"Bajar de nivel\"]').click()")
    await p.click("Guardar marcadores")
    with pymupdf.open(stream=await p.result()) as d:
        assert d.get_toc() == [[1, "Uno", 1], [1, "Dos", 2], [2, "Tercero", 3]], d.get_toc()
    await p.go("scan_to_pdf")
    await p.click("Usar la cámara")
    await p.wait("document.querySelector('video')?.videoWidth>0")
    await asyncio.sleep(1)
    await p.click("Capturar página")
    await p.wait("document.querySelector('#toast').textContent.includes('capturada')")
    await p.click("Terminar")
    await p.wait("document.querySelectorAll('main .files li').length===1")
    await p.click("Escanear a PDF")
    with pymupdf.open(stream=await p.result()) as d:
        assert "Informe" in d[0].get_text()


async def folders_and_mobile(p, tmp):
    await p.go("carpetas")
    await p.wait("document.querySelector('main').textContent.includes('Primero guarda un flujo')")
    await p.http.post(URL + "/api/flows", json={"name": "Nombrar", "steps": [{"tool": "rename", "options": {"template": "{titulo}"}}]})
    (tmp / "Entrada").mkdir()
    await p.go("")
    await p.go("carpetas")
    await p.wait("document.querySelector('.watchform input')")
    await p.js(f"document.querySelector('.watchform input').value={json.dumps(str(tmp / 'Entrada'))}")
    await p.click("Vigilar carpeta")
    await p.wait("[...document.querySelectorAll('button')].some(b=>b.textContent==='Dejar de vigilar')")
    text_pdf(tmp / "Entrada" / "escaneo 1.pdf")
    await p.wait("document.querySelector('main').textContent.includes('Listo: Informe anual')")
    await p.cmd("Emulation.setDeviceMetricsOverride", width=375, height=800, deviceScaleFactor=1, mobile=True)
    for place in ("carpetas", "ajustes", "sign", ""):
        await p.go(place)
        assert await p.js("document.documentElement.scrollWidth") <= 375, place
    await p.go("page_numbers")
    await p.files(tmp / "a.pdf")
    await p.click("Numerar páginas")
    await p.result()
    await p.wait("document.querySelectorAll('.strip img').length===3")
    assert await p.js("document.documentElement.scrollWidth") <= 375
    await p.click("Ver")
    await p.wait("document.querySelector('dialog .sheetview')")
    await p.shot("movil")


async def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        tmp = Path(folder)
        env = os.environ | {"PLIEGO_DATA": str(tmp / "data"), "PLIEGO_HIDDEN": "1", "PLIEGO_REGISTRY": r"Software\PliegoInterfaz"}
        os.environ["PLIEGO_REGISTRY"] = env["PLIEGO_REGISTRY"]
        server = subprocess.Popen([sys.executable, str(HERE.parent / "app.py"), str(PORT), "--no-browser"], env=env)
        sheet = Image.open(scan_png(tmp)).convert("RGB")
        with pymupdf.open(text_pdf(tmp / "scan.pdf", 1)):
            pass
        photo = Image.new("RGB", (1920, 1920), (50, 40, 35))
        photo.paste(sheet.resize((1100, 1556)), (400, 180))
        frame = io.BytesIO()
        photo.rotate(5, fillcolor=(50, 40, 35)).save(frame, "JPEG", quality=92)
        (tmp / "cam.mjpeg").write_bytes(frame.getvalue() * 3)
        browser = subprocess.Popen([
            engine.chromium(), "--headless=new", f"--user-data-dir={tmp / 'profile'}", f"--remote-debugging-port={DEBUG}", "--no-first-run",
            "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
            f"--use-file-for-fake-video-capture={tmp / 'cam.mjpeg'}", "--window-size=1280,900", "about:blank"])
        try:
            async with aiohttp.ClientSession() as http:
                for _ in range(100):
                    try:
                        tabs = await (await http.get(f"http://127.0.0.1:{DEBUG}/json")).json()
                        await http.get(URL + "/api/tools")
                        break
                    except aiohttp.ClientError:
                        await asyncio.sleep(.3)
                p = Page(http, await http.ws_connect(next(t for t in tabs if t["type"] == "page")["webSocketDebuggerUrl"], max_msg_size=0))
                await p.cmd("Runtime.enable")
                await p.cmd("Page.enable")
                await p.cmd("Page.setInterceptFileChooserDialog", enabled=True)
                await p.cmd("Page.navigate", url=URL)
                await p.wait("document.querySelectorAll('.choices button').length>35")
                for step in (chain_and_cancel, preview, editing, signature, batch, bookmarks_and_camera, folders_and_mobile):
                    start = time.time()
                    try:
                        await step(p, tmp)
                    except BaseException:
                        await p.shot("fallo")
                        raise
                    print(f"ok    {step.__name__:24}{time.time() - start:5.1f} s", flush=True)
                assert not p.errors, p.errors
                print("ok    sin errores de consola")
                await http.post(URL + "/api/quit")
                server.wait(15)
        finally:
            for process in (browser, server):
                if process.poll() is None:
                    for child in [*psutil.Process(process.pid).children(recursive=True), process]:
                        child.kill()
            import windows
            windows.remove(env["PLIEGO_REGISTRY"])
            log = tmp / "data" / "pliego.log"
            if log.exists():
                print("REGISTRO:", log.read_text("utf-8")[-2000:])


if __name__ == "__main__":
    asyncio.run(main())
