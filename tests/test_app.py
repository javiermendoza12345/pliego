"""Checks the web server with a private data folder. Usage: python tests/test_app.py"""
import json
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


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp)
        env = os.environ | {"PLIEGO_DATA": str(tmp / "data")}
        server = subprocess.Popen([sys.executable, str(HERE.parent / "app.py"), str(PORT), "--no-browser"], env=env)
        try:
            until(ready)
            protection()
            jobs_and_cancel(tmp, server)
            watching(tmp)
            family = psutil.Process(server.pid).children(recursive=True)
            assert api.post("/api/quit").status_code == 200
            assert server.wait(15) == 0
            until(lambda: not [p for p in family if p.is_running()], 10)
            assert not list(Path(tempfile.gettempdir()).glob(f"pliego-{PORT}/*"))
            print("ok    cierre limpio")
        finally:
            for p in [*psutil.Process(server.pid).children(recursive=True), server] if server.poll() is None else []:
                p.kill()
            log = tmp / "data" / "pliego.log"
            if log.exists():
                print("REGISTRO:", log.read_text("utf-8")[-2500:])
