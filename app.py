"""Local web server. Listens only on 127.0.0.1."""
import asyncio
import json
import logging
import logging.handlers
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

import pymupdf
import uvicorn
from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

import engine
import watch
import windows
import workers

PORT = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 8765
ROOT = Path(__file__).parent
FLOWS = engine.DATA / "workflows.json"
SIGNATURES = engine.DATA / "signatures.bin"
WORK = Path(tempfile.gettempdir()) / f"pliego-{PORT}"
KEEP_SECONDS = 3 * 3600
log = logging.getLogger("pliego")
files, jobs, inboxes = {}, {}, {}
render_lock = threading.Lock()  # MuPDF is not thread-safe.
inbox_lock = threading.Lock()
pool = watcher = server = None


def clean(older_than=0):
    limit = time.time() - older_than
    # Running jobs keep their folder and the files they are reading.
    in_use = set().union(*(j["folders"] for j in list(jobs.values()) if j["state"] == "running"))
    for key, job in list(jobs.items()):
        if job["time"] <= limit and job["state"] != "running":
            jobs.pop(key, None)
    for key, f in list(files.items()):
        if f["time"] <= limit and not in_use & {p.name for p in f["path"].parents}:
            files.pop(key, None)
    for key, box in list(inboxes.items()):
        if box["time"] <= limit and box["opened"]:
            inboxes.pop(key, None)
    for folder in WORK.glob("*"):
        if folder.name not in in_use and folder.stat().st_mtime <= limit:
            shutil.rmtree(folder, ignore_errors=True)


@asynccontextmanager
async def lifespan(_):
    global pool, watcher
    WORK.mkdir(exist_ok=True)
    clean()
    pool = workers.Pool(2)
    watcher = watch.Watcher(engine.DATA / "watch.json", launch_watched)
    watcher.start()

    async def janitor():
        while True:
            await asyncio.sleep(600)
            clean(KEEP_SECONDS)
    task = asyncio.create_task(janitor())
    yield
    task.cancel()
    watcher.stopped.set()
    pool.close()
    jobs.clear()
    clean()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def local_only(request: Request, call_next):
    """Block DNS rebinding and requests coming from other web pages."""
    hosts = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
    origin = request.headers.get("origin")
    if request.headers.get("host") not in hosts or (origin and origin.removeprefix("http://") not in hosts):
        return JSONResponse({"detail": "Acceso no permitido."}, 403)
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data: blob:; media-src blob:; "
                                                   "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "no-cache"
    return response


def register(path, name=None):
    key = uuid.uuid4().hex
    path = Path(path)
    files[key] = {"path": path, "name": name or path.name, "time": time.time()}
    return {"id": key, "name": files[key]["name"], "size": path.stat().st_size}


def lookup(key):
    if key not in files or not files[key]["path"].exists():
        raise HTTPException(404, "El archivo ya no está disponible. Vuelve a añadirlo.")
    return files[key]


@app.get("/api/tools")
def tools():
    return {"tools": engine.TOOLS, "libreoffice": bool(engine.soffice())}


@app.post("/api/files")
def upload(file: UploadFile):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", Path(file.filename or "archivo").name)[-150:]
    path = new_file(name)
    with open(path, "wb") as f:
        shutil.copyfileobj(file.file, f)
    return register(path, name)


def new_file(name):
    folder = WORK / uuid.uuid4().hex
    folder.mkdir()
    return folder / ("source" + Path(name).suffix.lower())


@app.get("/api/files/{key}/info")
def info(key: str):
    path = lookup(key)["path"]
    with render_lock:
        try:
            with pymupdf.open(path) as doc:
                if doc.needs_pass:
                    return {"locked": True, "pages": [], "toc": []}
                return {"locked": False, "pages": [[p.rect.width, p.rect.height] for p in doc], "toc": doc.get_toc()}
        except Exception:
            raise HTTPException(422, "No se pudo leer el PDF. Prueba con «Reparar».") from None


@app.get("/api/files/{key}/page/{number}")
def page_image(key: str, number: int, w: int = 220):
    path = lookup(key)["path"]
    with render_lock, pymupdf.open(path) as doc:
        if doc.needs_pass or not 0 <= number < doc.page_count:
            raise HTTPException(404, "Página no disponible.")
        k = max(40, min(w, 2400)) / doc[number].rect.width
        png = doc[number].get_pixmap(matrix=pymupdf.Matrix(k, k)).tobytes("png")
    return Response(png, media_type="image/png")


@app.get("/api/files/{key}/content/{number}")
def page_content(key: str, number: int):
    """Text lines and form fields of a page, in displayed coordinates."""
    path = lookup(key)["path"]
    with render_lock, pymupdf.open(path) as doc:
        if doc.needs_pass or not 0 <= number < doc.page_count:
            raise HTTPException(404, "Página no disponible.")
        page, lines, fields = doc[number], [], []
        for block in page.get_text("dict")["blocks"]:
            for line in block.get("lines", []):
                text = "".join(s["text"] for s in line["spans"])
                if text.strip():
                    s, r = line["spans"][0], pymupdf.Rect(line["bbox"]) * page.rotation_matrix
                    lines.append({"box": list(r), "text": text, "size": s["size"], "bold": bool(s["flags"] & 16),
                                  "font": "mono" if s["flags"] & 8 else "serif" if s["flags"] & 4 else "sans",
                                  "color": f"#{s['color'] & 0xFFFFFF:06x}"})
        for f in page.widgets():
            fields.append({"id": f.xref, "box": list(f.rect * page.rotation_matrix), "name": f.field_name,
                           "type": f.field_type_string, "choices": f.choice_values,
                           "value": f.field_value, "multiline": bool((f.field_flags or 0) & 4096)})
    return {"lines": lines, "fields": fields}


@app.get("/api/files/{key}/download")
def download(key: str):
    f = lookup(key)
    return FileResponse(f["path"], filename=f["name"])


@app.get("/api/zip")
def download_zip(ids: str):
    chosen = [lookup(k) for k in ids.split(",")]
    folder = WORK / uuid.uuid4().hex
    folder.mkdir()
    dest, used = folder / "pliego.zip", set()
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for n, f in enumerate(chosen, 1):
            name = f["name"] if f["name"] not in used else f"{n}_{f['name']}"
            used.add(name)
            z.write(f["path"], name)
    return FileResponse(dest, filename="pliego.zip")


def prepare(steps):
    """Validate steps and turn file options into real paths."""
    catalogue, result = {t["id"]: t for t in engine.TOOLS}, []
    if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
        raise HTTPException(400, "El flujo no es válido.")
    for s in steps:
        tool = catalogue.get(s.get("tool"))
        if not tool:
            raise HTTPException(400, "Herramienta desconocida.")
        opts = {f["key"]: f["default"] for f in tool["fields"]} | (s.get("options") or {})
        for f in tool["fields"]:
            if f["type"] == "file" and opts.get(f["key"]):
                opts[f["key"]] = str(lookup(opts[f["key"]])["path"])
        result.append((tool["id"], opts))
    return result


def check_types(steps, paths):
    first = next(t for t in engine.TOOLS if t["id"] == steps[0][0])
    if len(paths) < first["min"]:
        raise HTTPException(400, f"Esta herramienta necesita al menos {first['min']} archivo(s).")
    if any(p.suffix.lower() not in first["accept"] for p in paths):
        raise HTTPException(400, "Alguno de los archivos no es del tipo que admite esta herramienta.")


def launch(steps, sources, done=None):
    """Queue a job for [(path, name)]. done(paths, error message) runs when it ends."""
    key = uuid.uuid4().hex
    folder = WORK / key
    folders = {key} | {p.parent.name for p, _ in sources}
    folders |= {Path(v).parent.name for _, o in steps for v in o.values() if isinstance(v, str) and str(WORK) in v}
    job = jobs[key] = {"state": "running", "time": time.time(), "folders": folders}

    def finish(result, error):
        paths, detail = [], None
        if error is None:
            paths, note = result
            job.update(files=[register(p) for p in paths], note=note, state="done")
        elif isinstance(error, workers.Cancelled):
            detail = "Trabajo cancelado."
            job.update(state="cancelled")
            shutil.rmtree(folder, ignore_errors=True)
        elif isinstance(error, workers.JobError):
            detail = str(error)
            job.update(state="error", detail=detail)
        else:
            log.error("Job failed: %s\n%s", steps[0][0], error)
            detail = "No se pudo completar. El detalle técnico está en data/pliego.log."
            job.update(state="error", detail=detail)
        if done:
            done(paths, detail)
    heavy = any(t == "ask" or "ai" in (o.get("mode"), o.get("engine")) for t, o in steps)
    job["ticket"] = pool.submit((steps, [(str(p), n) for p, n in sources], str(folder)), finish, exclusive=heavy)
    return key


@app.post("/api/run")
async def start(request: Request):
    body = await request.json()
    steps = prepare(body.get("steps"))
    source = [lookup(k) for k in body.get("files", [])]
    check_types(steps, [f["path"] for f in source])
    return {"job": launch(steps, [(f["path"], f["name"]) for f in source])}


def find_job(key):
    if key not in jobs:
        raise HTTPException(404, "El trabajo ya no existe.")
    return jobs[key]


@app.get("/api/jobs/{key}")
def job_state(key: str):
    job = find_job(key)
    state = {k: job[k] for k in ("state", "files", "note", "detail") if k in job}
    if job["state"] == "running" and "ticket" in job:
        try:
            state["progress"] = (WORK / key / "_progress.txt").read_text(encoding="utf-8")
        except OSError:
            state["progress"] = "" if job["ticket"].started else "En cola, esperando a que termine otro trabajo"
    return state


@app.delete("/api/jobs/{key}")
def cancel_job(key: str):
    job = find_job(key)
    if job["state"] == "running" and "ticket" in job:
        pool.cancel(job["ticket"])
    return {"ok": True}


@app.delete("/api/files")
def forget():
    clean()
    return {"ok": True}


def read_flows():
    return json.loads(FLOWS.read_text(encoding="utf-8")) if FLOWS.exists() else []


@app.get("/api/flows")
def flows():
    return read_flows()


@app.post("/api/flows")
async def save_flow(request: Request):
    body = await request.json()
    name = str(body.get("name", "")).strip()[:60]
    if not name:
        raise HTTPException(400, "Ponle un nombre al flujo.")
    catalogue, steps = {t["id"]: t for t in engine.TOOLS}, []
    for s in body.get("steps") or []:
        tool = catalogue.get(s.get("tool"))
        if not tool or tool["view"] not in (None, "camera"):
            raise HTTPException(400, "Una de las herramientas no se puede automatizar.")
        # Secrets and temporary files are never written to disk.
        plain = {f["key"] for f in tool["fields"] if f["type"] not in ("password", "file")}
        steps.append({"tool": tool["id"], "options": {k: v for k, v in (s.get("options") or {}).items() if k in plain}})
    if not steps:
        raise HTTPException(400, "Añade al menos un paso.")
    FLOWS.parent.mkdir(exist_ok=True)
    data = [f for f in read_flows() if f["name"] != name] + [{"name": name, "steps": steps}]
    FLOWS.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


@app.delete("/api/flows/{name}")
def delete_flow(name: str):
    data = [f for f in read_flows() if f["name"] != name]
    if FLOWS.exists():
        FLOWS.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


# ---------- files sent from the Explorer menu ----------

@app.post("/api/inbox")
async def receive(request: Request):
    """Explorer sends each selected file separately; the ones that arrive together share a window."""
    body = await request.json()
    path, tool = Path(str(body.get("path", ""))), str(body.get("tool", ""))
    known = next((t for t in engine.TOOLS if t["id"] == tool), None)
    accept = known["accept"] if known else {e for t in engine.TOOLS for e in t["accept"]} if tool == "inicio" else ()
    if not path.is_absolute() or not path.is_file():
        raise HTTPException(400, f"No se encuentra «{path.name}».")
    if path.suffix.lower() not in accept:
        raise HTTPException(400, f"«{path.name}» no es de un tipo que admita esta herramienta.")
    copy = new_file(path.name)
    try:
        await asyncio.to_thread(shutil.copyfile, path, copy)
    except OSError:
        raise HTTPException(400, f"No se pudo leer «{path.name}». Puede estar abierto en otro programa.") from None
    entry = register(copy, path.name)
    with inbox_lock:
        key = next((k for k, b in inboxes.items() if b["tool"] == tool and not b["opened"]), None)
        if key is None:
            key = uuid.uuid4().hex
            inboxes[key] = {"tool": tool, "files": [], "opened": False}
        box = inboxes[key]
        box["files"].append(entry)
        box["time"] = time.time()
        if "timer" in box:
            box["timer"].cancel()
        box["timer"] = threading.Timer(1.2, open_inbox, [key])
        box["timer"].daemon = True
        box["timer"].start()
    return {"inbox": key}


def open_inbox(key):
    with inbox_lock:
        box = inboxes.get(key)
        # A file may have arrived while this timer was already firing; its own timer opens the window.
        if not box or box["opened"] or time.time() - box["time"] < 1:
            return
        box["opened"] = True
    show(f"#{'' if box['tool'] == 'inicio' else box['tool']}/{key}")


@app.get("/api/inbox/{key}")
def inbox(key: str):
    if key not in inboxes:
        raise HTTPException(404, "Esos archivos temporales ya se borraron. Vuelve a añadirlos.")
    natural = lambda f: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", f["name"].casefold())]
    return sorted((f for f in inboxes[key]["files"] if f["id"] in files), key=natural)


# ---------- settings ----------

@app.get("/api/system")
def system():
    return windows.state(PORT)


@app.post("/api/system")
async def change_system(request: Request):
    body = await request.json()
    try:
        if isinstance(body.get("autostart"), bool):
            windows.set_autostart(body["autostart"], PORT)
        if isinstance(body.get("menu"), bool):
            windows.set_menu(body["menu"], PORT)
    except OSError:
        log.exception("The registry could not be changed")
        raise HTTPException(500, "Windows no permitió el cambio.") from None
    return windows.state(PORT)


def read_signatures():
    try:
        return json.loads(windows.unprotect(SIGNATURES.read_bytes())) if SIGNATURES.exists() else []
    except (OSError, ValueError):
        log.warning("The saved signatures could not be read.")  # Copied from another user or computer.
        return []


def write_signatures(items):
    SIGNATURES.parent.mkdir(exist_ok=True)
    draft = SIGNATURES.with_suffix(".tmp")
    draft.write_bytes(windows.protect(json.dumps(items).encode()))
    draft.replace(SIGNATURES)
    return items


@app.get("/api/signatures")
def signatures():
    return read_signatures()


@app.post("/api/signatures")
async def save_signature(request: Request):
    body = await request.json()
    data, ratio = body.get("data"), body.get("ratio")
    if not isinstance(data, str) or len(data) > 4_000_000 or not re.fullmatch(r"data:image/png;base64,[A-Za-z0-9+/=]+", data) \
            or not isinstance(ratio, (int, float)) or not 0 < ratio < 50:
        raise HTTPException(400, "La firma no es válida.")
    items = [s for s in read_signatures() if s["data"] != data]
    if len(items) >= 5:
        raise HTTPException(400, "Ya hay cinco firmas guardadas. Borra alguna antes.")
    return write_signatures([{"id": uuid.uuid4().hex, "data": data, "ratio": ratio}, *items])


@app.delete("/api/signatures/{key}")
def delete_signature(key: str):
    items = [s for s in read_signatures() if s["id"] != key]
    if items:
        return write_signatures(items)
    SIGNATURES.unlink(missing_ok=True)
    return []


# ---------- watched folders ----------

def flow_steps(name):
    flow = next((f for f in read_flows() if f["name"] == name), None)
    if not flow:
        raise HTTPException(400, f"El flujo «{name}» ya no existe.")
    return prepare(flow["steps"])


def launch_watched(name, path, done):
    steps = flow_steps(name)
    first = next(t for t in engine.TOOLS if t["id"] == steps[0][0])
    if path.suffix.lower() not in first["accept"]:
        return False
    # Work on a copy, so the original can be moved or edited meanwhile.
    copy = new_file(path.name)
    shutil.copyfile(path, copy)
    launch(steps, [(copy, path.name)], done)
    return True


@app.get("/api/watch")
def watched():
    return watcher.state()


@app.post("/api/watch")
async def add_watch(request: Request):
    body = await request.json()
    text, name = str(body.get("folder", "")).strip().strip('"'), str(body.get("flow", ""))
    folder = Path(text)
    if not text or not folder.is_absolute() or not folder.is_dir():
        raise HTTPException(400, "Elige una carpeta que exista, con su ruta completa.")
    folder = folder.resolve()
    if folder == Path(folder.anchor) or folder.is_relative_to(WORK.resolve()) or folder.name == watch.RESULTS:
        raise HTTPException(400, "Elige otra carpeta: esa no se puede vigilar.")
    for tool, opts in flow_steps(name):
        if tool in ("merge", "compare", "fill_batch"):
            raise HTTPException(400, "Ese flujo necesita varios archivos a la vez y aquí se procesan de uno en uno.")
        if tool == "protect" or opts.get("kind") == "image":
            raise HTTPException(400, "Ese flujo pide una contraseña o una imagen, que Pliego nunca guarda.")
    watcher.add(folder, name)
    return watcher.state()


@app.post("/api/watch/remove")
async def remove_watch(request: Request):
    watcher.remove((await request.json()).get("folder"))
    return watcher.state()


@app.post("/api/pick-folder")
def pick_folder():
    """Native folder dialog: browsers do not reveal real paths."""
    code = ("import sys,tkinter as t;from tkinter import filedialog as d;r=t.Tk();r.withdraw();"
            "r.attributes('-topmost',True);p=d.askdirectory(parent=r,title='Carpeta que vigilará Pliego');"
            "sys.stdout.buffer.write((p or '').encode('utf-8'))")
    try:
        done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, timeout=300,
                              creationflags=engine.NO_WINDOW)
    except subprocess.TimeoutExpired:
        return {"folder": ""}
    if done.returncode:
        raise HTTPException(500, "No se pudo abrir el selector. Escribe la ruta a mano.")
    return {"folder": done.stdout.decode("utf-8")}


@app.post("/api/quit")
def leave():
    server.should_exit = True
    return {"ok": True}


app.mount("/", StaticFiles(directory=ROOT / "static", html=True))


def running():
    """True when another Pliego already uses the port."""
    import httpx
    try:
        return "libreoffice" in httpx.get(f"http://127.0.0.1:{PORT}/api/tools", timeout=2, trust_env=False).json()
    except (httpx.HTTPError, ValueError):
        return False


def show(place=""):
    """Open Pliego in its own window, or in the default browser with --browser."""
    url = f"http://127.0.0.1:{PORT}/{place}"
    if os.environ.get("PLIEGO_HIDDEN"):  # Automatic tests.
        return
    exe = engine.chromium() if "--browser" not in sys.argv else None
    subprocess.Popen([exe, f"--app={url}"]) if exe else webbrowser.open(url)


def reserve():
    """Take the port before anything else: a second copy must not clean the files of the first one."""
    s = socket.socket()
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("127.0.0.1", PORT))
        return s
    except OSError:
        s.close()
        return None


def main():
    global server
    if sys.stdout is None or sys.stderr is None:  # pythonw has no console.
        sys.stdout = sys.stderr = open(os.devnull, "w")
    visible, place = "--no-browser" not in sys.argv, reserve()
    if place is None:
        # Another Pliego may still be starting.
        for _ in range(20):
            if running():
                if visible:
                    show()
                return
            time.sleep(.5)
        sys.exit(f"El puerto {PORT} lo está usando otro programa. Prueba con otro: app.py 9000")
    engine.DATA.mkdir(exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(engine.DATA / "pliego.log", maxBytes=1_000_000, backupCount=1,
                                                   encoding="utf-8", delay=True)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.getLogger().addHandler(handler)
    if visible:
        threading.Timer(1.5, show).start()
    print(f"Pliego está listo en http://127.0.0.1:{PORT}  (Ctrl+C para cerrar)")
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", log_config=None, timeout_graceful_shutdown=3))
    server.run(sockets=[place])


if __name__ == "__main__":
    main()
