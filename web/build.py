"""Builds the web version in docs/ from the desktop code.

Usage: python web/build.py             writes docs/
       python web/build.py --check     fails when docs/ is out of date
       python web/build.py --libraries looks up the library files again (needs internet)
"""
import base64
import copy
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).parent
ROOT, DOCS = HERE.parent, HERE.parent / "docs"
sys.path.insert(0, str(ROOT))
import engine  # noqa: E402

PYODIDE = "https://cdn.jsdelivr.net/pyodide/v0.29.5/full/"
TESSERACT = "https://cdn.jsdelivr.net/npm/tesseract.js@5.1.1/dist/tesseract.min.js"
# The last versions that work with the packages of that Pyodide release.
WHEELS = {"pymupdf": "1.28.2", "openpyxl": "3.1.5", "et-xmlfile": "2.0.0", "python-docx": "1.2.0", "pdf2docx": "0.5.13",
          "python-pptx": "1.0.2", "xlsxwriter": "3.3.7", "mammoth": "1.13.1", "cobble": "0.1.4", "pymupdf4llm": "0.0.27",
          "pyhanko": "0.34.1", "pyhanko-certvalidator": "0.30.2", "oscrypto": "1.3.0", "asn1crypto": "1.5.1",
          "uritools": "7.0.3", "tzlocal": "5.4.5", "fire": "0.7.1", "termcolor": "3.4.0"}
GROUPS = {
    "base": (["pymupdf"], []), "pillow": ([], ["pillow"]), "sheet": (["openpyxl", "et-xmlfile"], []),
    "vision": ([], ["numpy", "opencv-python"]), "word": (["mammoth", "cobble"], []),
    "docx": (["python-docx", "pdf2docx", "fire", "termcolor"], ["lxml", "numpy", "opencv-python", "fonttools", "typing-extensions"]),
    "slides": (["python-pptx", "xlsxwriter"], ["lxml", "pillow", "typing-extensions"]), "markdown": (["pymupdf4llm"], []),
    "sign": (["pyhanko", "pyhanko-certvalidator", "oscrypto", "asn1crypto", "uritools", "tzlocal"],
             ["cryptography", "lxml", "requests", "pyyaml", "tzdata"])}
NEEDS = {"excel_to_pdf": ["sheet"], "pdf_to_excel": ["sheet"], "fill_batch": ["sheet"], "word_to_pdf": ["word"], "pdf_to_word": ["docx"],
         "ppt_to_pdf": ["slides"], "pdf_to_ppt": ["slides"], "pdf_to_text": ["markdown"], "sign": ["sign", "pillow"], "verify_signatures": ["sign"],
         "image_to_pdf": ["pillow"], "scan_to_pdf": ["pillow", "vision"], "compare": ["vision"], "edit": ["pillow"], "forms": ["pillow"],
         "watermark": ["pillow"], "redact": ["pillow"]}
# These need Java, a real browser or models too big for a page.
ABSENT = {"check_pdfa", "html_to_pdf", "translate", "ask"}


def libraries():
    import httpx
    client = httpx.Client(timeout=60, follow_redirects=True)
    wheels = {}
    for name, version in WHEELS.items():
        found = [u for u in client.get(f"https://pypi.org/pypi/{name}/{version}/json").raise_for_status().json()["urls"]
                 if u["filename"].endswith("wasm32.whl" if name == "pymupdf" else "none-any.whl")]
        wheels[name] = {"url": found[0]["url"], "sha256": found[0]["digests"]["sha256"]} | ({"native": True} if name == "pymupdf" else {})
    script = client.get(TESSERACT).raise_for_status().content
    data = {"wheels": wheels, "tesseract": "sha384-" + base64.b64encode(hashlib.sha384(script).digest()).decode()}
    (HERE / "libraries.json").write_text(json.dumps(data, indent=1), encoding="utf-8", newline="\n")


def tools():
    result = []
    for tool in copy.deepcopy(engine.TOOLS):
        name = tool["id"]
        if name in ABSENT:
            continue
        drop = {"sign": {"stamp"}, "pdf_to_pdfa": {"check"}, "summarize": {"mode"}, "excel_to_pdf": {"fit"}}.get(name, set())
        tool["fields"] = [f for f in tool["fields"] if f["key"] not in drop]
        if name in ("word_to_pdf", "excel_to_pdf", "ppt_to_pdf"):
            tool["accept"] = tool["accept"][:1]
            tool["text"] += " El diseño complejo se simplifica."
        if name == "summarize":
            tool["text"] = "Extrae las frases más importantes del documento."
        result.append(tool)
    return result


def replaced(text, pairs):
    for old, new in pairs:
        assert text.count(old) == 1, f"{text.count(old)} times: {old[:70]}"
        text = text.replace(old, new)
    return text


def read(path):
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def engine_zip():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        entries = [(f"engine/{p.name}", read(p).encode()) for p in sorted((ROOT / "engine").glob("*.py"))]
        entries += [("browser.py", read(HERE / "browser.py").encode()), ("srgb.icc", (HERE / "srgb.icc").read_bytes())]
        for name, data in entries:
            # A fixed date and no compression give the same bytes on every computer.
            z.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), data)
    return buffer.getvalue()


def build():
    found = json.loads(read(HERE / "libraries.json"))
    app = replaced(read(ROOT / "static/app.js"), [
        ("Todo se procesa en este equipo. Sin límites de tamaño, de número de archivos ni de usos.",
         "Todo se procesa en tu navegador: los documentos no se suben a ningún sitio."),
        ("Guardarla cifrada en este equipo para la próxima vez", "Recordarla hasta que cierre esta pestaña"),
        ("Firma guardada en este equipo.", "Firma recordada hasta cerrar esta pestaña."),
        ("{flujos: flowsPage, carpetas: foldersPage, ajustes: settingsPage}", "{flujos: flowsPage}")])
    names = {"libraries.json": {"pyodide": PYODIDE, "wheels": found["wheels"], "tools": NEEDS,
                                "groups": {k: {"wheels": w, "pyodide": p} for k, (w, p) in GROUPS.items()}},
             "tools.json": tools()}
    return {**{k: json.dumps(v, ensure_ascii=False).encode() for k, v in names.items()},
            "app.js": app.encode(), "style.css": (read(ROOT / "static/style.css") + read(HERE / "extra.css")).encode(),
            "icon.svg": read(ROOT / "static/icon.svg").encode(), "engine.zip": engine_zip(),
            "index.html": read(HERE / "index.html").encode(), "worker.js": read(HERE / "worker.js").encode(),
            "backend.js": read(HERE / "backend.js").replace("@@TESSERACT@@", found["tesseract"]).encode()}


if __name__ == "__main__":
    if "--libraries" in sys.argv:
        libraries()
    made = build()
    if "--check" in sys.argv:
        old = [n for n, data in made.items() if not (DOCS / n).exists()
               or (DOCS / n).read_bytes().replace(b"\r\n", b"\n") != data.replace(b"\r\n", b"\n")]
        sys.exit(f"docs/ no está al día: {', '.join(old)}. Ejecuta: python web/build.py" if old else 0)
    for name, data in made.items():
        (DOCS / name).write_bytes(data)
    print(f"docs/: {len(made)} archivos, {sum(map(len, made.values())) // 1024} KB")
