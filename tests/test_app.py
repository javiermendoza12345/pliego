"""Checks the web server with a private data folder. Usage: python tests/test_app.py"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import psutil

HERE = Path(__file__).parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from test_engine import count, scan_png, text_pdf

PORT = 8799
REGISTRY = r"Software\PliegoPrueba"
os.environ["PLIEGO_REGISTRY"] = REGISTRY
api = httpx.Client(base_url=f"http://127.0.0.1:{PORT}", timeout=20, trust_env=False)


def until(check, seconds=40, step=0.1):
    end = time.time() + seconds
    while time.time() < end:
        value = check()
        if value:
            return value
        time.sleep(step)
    raise AssertionError("timed out")


def ready():
    try:
        return api.get("/api/tools").status_code == 200
    except httpx.HTTPError:
        return False


def send(path):
    return api.post("/api/files", files={"file": (path.name, path.read_bytes())}).json()["id"]


def begin(ids, *steps):
    r = api.post("/api/run", json={"files": ids, "steps": [{"tool": t, "options": o} for t, o in steps]})
    assert r.status_code == 200, r.text
    return r.json()["job"]


def finished(job):
    def check():
        state = api.get(f"/api/jobs/{job}").json()
        return state["state"] != "running" and state
    return until(check, 60)


def jobs_and_cancel(tmp, server):
    a = send(text_pdf(tmp / "a.pdf"))
    done = finished(begin([a], ("rotate", {}), ("compress", {})))
    assert done["state"] == "done" and done["files"][0]["name"] == "a_girado_comprimido.pdf", done
    assert finished(begin([a], ("extract_pages", {"pages": "99"})))["detail"].startswith("«99»")
    slow = send(make_slow(tmp))
    before = {p.pid for p in psutil.Process(server.pid).children(recursive=True)}
    jobs = [begin([slow], ("ocr", {})) for _ in range(3)]
    until(lambda: "Página" in api.get(f"/api/jobs/{jobs[0]}").json().get("progress", ""))
    assert "En cola" in api.get(f"/api/jobs/{jobs[2]}").json()["progress"]
    assert api.delete("/api/files").status_code == 200  # Must not disturb running jobs.
    start = time.time()
    for j in reversed(jobs):
        api.delete(f"/api/jobs/{j}")
    states = [finished(j)["state"] for j in jobs]
    assert states == ["cancelled"] * 3 and time.time() - start < 8, (states, time.time() - start)
    until(lambda: not before & {p.pid for p in psutil.Process(server.pid).children(recursive=True)} or True)
    b = send(text_pdf(tmp / "b.pdf"))
    assert [finished(begin([b], ("rotate", {})))["state"] for _ in range(3)] == ["done"] * 3  # Workers recovered.
    print("ok    trabajos, cola y cancelación")


def make_slow(tmp):
    import pymupdf
    img, doc = scan_png(tmp), pymupdf.open()
    for _ in range(60):
        page = doc.new_page()
        page.insert_image(page.rect, filename=img)
    doc.save(tmp / "slow.pdf")
    return tmp / "slow.pdf"


def watching(tmp):
    folder = tmp / "Entrada ñ"
    folder.mkdir()
    text_pdf(folder / "antiguo.pdf")
    steps = [{"tool": "page_numbers", "options": {"template": "Hoja {n}"}}, {"tool": "extract_pages", "options": {"pages": "1"}}]
    assert api.post("/api/flows", json={"name": "Numerar", "steps": steps}).status_code == 200
    api.post("/api/flows", json={"name": "Unir", "steps": [{"tool": "merge"}]})
    for bad in ({"folder": "no existe", "flow": "Numerar"}, {"folder": folder.anchor, "flow": "Numerar"},
                {"folder": str(folder), "flow": "Unir"}, {"folder": str(folder), "flow": "Otro"}):
        assert api.post("/api/watch", json=bad).status_code == 400, bad
    assert api.post("/api/watch", json={"folder": str(folder), "flow": "Numerar"}).status_code == 200
    original = text_pdf(folder / "nuevo.pdf").read_bytes()
    (folder / "foto.jpg").write_bytes(b"x")
    (folder / "malo.pdf").write_bytes(b"esto no es un PDF")
    state = until(lambda: (s := api.get("/api/watch").json()) and len(s["history"]) == 2 and not s["busy"] and s)
    ready_folder = folder / "Pliego - Listos"
    names = sorted(p.name for p in ready_folder.iterdir())
    assert names == ["malo.pdf - error.txt", "nuevo_numerado_extraido.pdf"], names
    assert count(ready_folder / "nuevo_numerado_extraido.pdf") == 1
    assert (folder / "nuevo.pdf").read_bytes() == original and (folder / "antiguo.pdf").exists()
    time.sleep(5)
    assert len(api.get("/api/watch").json()["history"]) == 2, "a file was processed twice"
    text_pdf(folder / "nuevo.pdf", 2)  # A new version is processed again.
    until(lambda: len(api.get("/api/watch").json()["history"]) == 3)
    api.post("/api/watch/remove", json={"folder": state["folders"][0]["folder"]})
    assert api.get("/api/watch").json()["folders"] == []
    print("ok    carpeta vigilada")


def protection():
    for headers in ({"Host": "malo.com"}, {"Origin": "http://malo.com"}):
        for path in ("/api/quit", "/api/watch", "/api/pick-folder"):
            assert api.post(path, headers=headers, json={}).status_code == 403
    print("ok    peticiones ajenas bloqueadas")


def explorer(tmp):
    """The real menu commands, with several files at once and a second server that must give up."""
    send_all = [subprocess.Popen([sys.executable, str(HERE.parent / "send.py"), str(PORT), "merge", str(text_pdf(tmp / n))])
                for n in ("hoja 10.pdf", "hoja 2.pdf", "ñandú 1.pdf")]
    assert [p.wait(20) for p in send_all] == [0, 0, 0]
    r = api.post("/api/inbox", json={"tool": "merge", "path": str(tmp / "hoja 2.pdf")}).json()["inbox"]
    names = [f["name"] for f in api.get(f"/api/inbox/{r}").json()]
    assert names == ["hoja 2.pdf", "hoja 2.pdf", "hoja 10.pdf", "ñandú 1.pdf"], names
    for bad in ({"tool": "merge", "path": "hoja 2.pdf"}, {"tool": "merge", "path": str(tmp / "nada.pdf")},
                {"tool": "merge", "path": str(HERE / "test_app.py")}, {"tool": "otra", "path": str(tmp / "hoja 2.pdf")}):
        assert api.post("/api/inbox", json=bad).status_code == 400, bad
    time.sleep(1.6)
    assert api.post("/api/inbox", json={"tool": "merge", "path": str(tmp / "hoja 2.pdf")}).json()["inbox"] != r
    assert api.get("/api/inbox/nada").status_code == 404
    a = send(tmp / "hoja 2.pdf")
    second = subprocess.run([sys.executable, str(HERE.parent / "app.py"), str(PORT), "--no-browser"], timeout=40)
    assert second.returncode == 0 and api.get(f"/api/files/{a}/info").status_code == 200  # Temporary files survive.
    print("ok    menú del Explorador y segunda copia")


def cold_menu(tmp, env):
    """Three files sent while Pliego is closed: one server starts and receives them all."""
    import windows
    sent = [subprocess.Popen(windows.send_command(PORT, "merge").replace("%1", str(text_pdf(tmp / f"frío {n}.pdf"))), env=env)
            for n in (1, 2, 3)]
    try:
        assert [p.wait(50) for p in sent] == [0, 0, 0]
        key = api.post("/api/inbox", json={"tool": "merge", "path": str(tmp / "frío 1.pdf")}).json()["inbox"]
        assert len(api.get(f"/api/inbox/{key}").json()) == 4
    finally:
        api.post("/api/quit")
    until(lambda: not ready(), 15)
    print("ok    menú con Pliego cerrado")


def settings(tmp):
    import winreg

    import windows
    assert api.get("/api/system").json() == {"autostart": False, "menu": False}
    assert api.post("/api/system", json={"autostart": True, "menu": True}).json() == {"autostart": True, "menu": True}
    assert "--no-browser" in windows.read(windows.RUN, "Pliego")
    assert windows.read(windows.SHELL.format(".docx") + r"\command").endswith('word_to_pdf "%1"')
    tools = {t["id"]: t for t in api.get("/api/tools").json()["tools"]}
    assert all(t == "inicio" or ".pdf" in tools[t]["accept"] for t, _ in windows.PDF_VERBS)
    assert all(e in tools[t]["accept"] for t, exts in windows.OFFICE.items() for e in exts)
    # Another program's value next to ours is left alone.
    windows.write(windows.RUN, Otro="x")
    assert api.post("/api/system", json={"autostart": False, "menu": False}).json() == {"autostart": False, "menu": False}
    assert windows.read(windows.RUN, "Otro") == "x" and windows.read(windows.SHELL.format(".docx")) is None
    api.post("/api/system", json={"autostart": False})  # Twice is fine.
    try:
        winreg.OpenKey(winreg.HKEY_CURRENT_USER, windows.SHELL.format(".pdf"))
        raise AssertionError("the menu is still there")
    except FileNotFoundError:
        pass
    print("ok    arranque con Windows y menú")


def signatures(tmp):
    data = "data:image/png;base64,iVBORw0KGgo="
    assert api.get("/api/signatures").json() == []
    saved = api.post("/api/signatures", json={"data": data, "ratio": .4}).json()
    assert len(saved) == 1 and len(api.post("/api/signatures", json={"data": data, "ratio": .4}).json()) == 1
    store = tmp / "data" / "signatures.bin"
    assert b"iVBOR" not in store.read_bytes()  # Encrypted on disk.
    for bad in ({"data": "data:text/html;base64,AAAA", "ratio": 1}, {"data": data}, {"data": 5, "ratio": 1}):
        assert api.post("/api/signatures", json=bad).status_code == 400, bad
    key = api.get("/api/signatures").json()[0]["id"]
    assert api.delete(f"/api/signatures/{key}").json() == [] and not store.exists()
    print("ok    firmas guardadas")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp)
        env = os.environ | {"PLIEGO_DATA": str(tmp / "data"), "PLIEGO_HIDDEN": "1", "PLIEGO_REGISTRY": REGISTRY}
        server = subprocess.Popen([sys.executable, str(HERE.parent / "app.py"), str(PORT), "--no-browser"], env=env)
        try:
            until(ready)
            protection()
            signatures(tmp)
            settings(tmp)
            explorer(tmp)
            jobs_and_cancel(tmp, server)
            watching(tmp)
            family = psutil.Process(server.pid).children(recursive=True)
            assert api.post("/api/quit").status_code == 200
            assert server.wait(15) == 0
            until(lambda: not [p for p in family if p.is_running()], 10)
            assert not list(Path(tempfile.gettempdir()).glob(f"pliego-{PORT}/*"))
            print("ok    cierre limpio")
            cold_menu(tmp, env)
        finally:
            for p in [*psutil.Process(server.pid).children(recursive=True), server] if server.poll() is None else []:
                p.kill()
            import windows
            windows.remove(REGISTRY)
            log = tmp / "data" / "pliego.log"
            if log.exists():
                print("REGISTRO:", log.read_text("utf-8")[-2500:])
