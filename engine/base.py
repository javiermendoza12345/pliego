"""Shared helpers: opening, saving, downloads, progress and option parsing."""
import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

import pymupdf

DATA = Path(os.environ.get("PLIEGO_DATA") or Path(__file__).parent.parent / "data")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif"}


class UserError(Exception):
    """An error whose message is safe and useful to show to the user."""


_status = {"file": None, "prefix": ""}


def progress(text):
    """Tell the interface what the current job is doing."""
    if _status["file"]:
        try:
            _status["file"].write_text(_status["prefix"] + text, encoding="utf-8")
        except OSError:
            pass  # The server may be reading it; the next update will get through.


def note(out, text):
    with open(out / "_note.txt", "a", encoding="utf-8") as f:
        f.write(text)


def download(url, dest, label, digest=None):
    """Download once, resuming partial files and checking the SHA-256 when known."""
    if dest.exists():
        return dest
    import httpx
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    try:
        have = part.stat().st_size if part.exists() else 0
        with httpx.stream("GET", url, timeout=60, follow_redirects=True,
                          headers={"Range": f"bytes={have}-"} if have else {}) as r:
            if r.status_code != 416:  # 416: the partial file was already complete.
                r.raise_for_status()
                if r.status_code != 206:
                    have = 0
                total, shown = have + int(r.headers.get("content-length", 0)), -1
                if shutil.disk_usage(dest.parent).free < total - have + 500 * 1024 ** 2:
                    raise UserError("No hay espacio suficiente en el disco para la descarga.")
                with open(part, "ab" if have else "wb") as f:
                    for chunk in r.iter_bytes(1024 * 256):
                        f.write(chunk)
                        have += len(chunk)
                        if total and have * 100 // total != shown:
                            shown = have * 100 // total
                            progress(f"{label}: {shown} %")
    except httpx.HTTPError as e:
        raise UserError("La descarga falló. Revisa tu conexión y repite: continuará donde se quedó.") from e
    if digest:
        with open(part, "rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                f.close()
                part.unlink()
                raise UserError("La descarga llegó dañada. Vuelve a intentarlo.")
    part.replace(dest)
    return dest


def open_pdf(path):
    try:
        doc = pymupdf.open(path)
    except Exception as e:
        raise UserError("No se pudo abrir el PDF. Prueba antes con «Reparar».") from e
    if doc.needs_pass:
        raise UserError("El PDF tiene contraseña. Quítala antes con «Desbloquear».")
    if not doc.is_pdf:
        raise UserError("El archivo no es un PDF.")
    return doc


def target(out, name, suffix="", ext=".pdf"):
    """Return a non-colliding output path derived from the original name."""
    stem = Path(name).stem + suffix
    path, n = out / (stem + ext), 2
    while path.exists():
        path, n = out / f"{stem} ({n}){ext}", n + 1
    return path


def save(doc, path):
    doc.save(path, garbage=3, deflate=True)
    doc.close()
    return path


def parse_pages(spec, total):
    """Parse '1-3, 5, 8-' into zero-based indexes. Empty means all pages."""
    spec = (spec or "").replace(" ", "")
    if not spec:
        return list(range(total))
    result = []
    for part in spec.split(","):
        m = re.fullmatch(r"(\d*)(-?)(\d*)", part)
        if not part or not m or not (m[1] or m[3]):
            raise UserError(f"Rango de páginas no válido: «{part}». Ejemplo: 1-3,5,8-")
        a = int(m[1] or 1)
        b = int(m[3] or total) if m[2] else a
        if not 1 <= a <= total or not 1 <= b <= total:
            raise UserError(f"«{part}» se sale del documento, que tiene {total} páginas.")
        result += range(a - 1, b) if a <= b else range(a - 1, b - 2, -1)
    return result


def number(value, low, high, label):
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise UserError(f"{label}: escribe un número.") from None
    if not low <= value <= high:
        raise UserError(f"{label}: debe estar entre {low:g} y {high:g}.")
    return value


def rgb(value):
    m = re.fullmatch(r"#([0-9a-fA-F]{6})", value or "")
    return tuple(int(m[1][i:i + 2], 16) / 255 for i in (0, 2, 4)) if m else (0, 0, 0)


def is_latin(text):
    try:
        text.encode("latin-1")
        return True
    except UnicodeEncodeError:
        return False


def invisible_text(page, words):
    """Add a searchable, invisible text layer. words = [(rect, text)]."""
    for rect, text in words:
        rect = pymupdf.Rect(rect)
        if not text.strip() or rect.is_empty:
            continue
        font = "helv" if is_latin(text) else "china-s"
        unit = pymupdf.get_text_length(text, fontname=font, fontsize=1)
        if unit <= 0:
            continue
        size = max(1, rect.height * 0.8)
        origin = pymupdf.Point(rect.x0, rect.y1 - rect.height * 0.2)
        stretch = pymupdf.Matrix(rect.width / (unit * size), 1)
        page.insert_text(origin, text, fontsize=size, fontname=font,
                         render_mode=3, morph=(origin, stretch))


def each(files, out, suffix, change):
    """Apply an in-place change to every PDF."""
    result = []
    for path, name in files:
        doc = open_pdf(path)
        doc = change(doc) or doc
        result.append(save(doc, target(out, name, suffix)))
    return result


def find_program(names, places):
    for n in names:
        if shutil.which(n):
            return shutil.which(n)
    for base in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        for p in places:
            full = Path(os.environ.get(base, "C:/")) / p
            if full.exists():
                return str(full)
    return None


def soffice():
    return find_program(["soffice"], ["LibreOffice/program/soffice.exe"])


def chromium():
    return find_program(["msedge", "chrome", "chromium"],
                        ["Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe"])
