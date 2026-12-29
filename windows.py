"""Optional links with Windows: start at sign-in, right-click menu and protected storage.

Everything lives under HKEY_CURRENT_USER, needs no administrator and is removed when switched off.
"""
import ctypes
import os
import sys
import winreg
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).parent
# Tests use another branch, so they never touch the real settings.
BASE = os.environ.get("PLIEGO_REGISTRY") or "Software"
RUN = BASE + r"\Microsoft\Windows\CurrentVersion\Run"
SHELL = BASE + r"\Classes\SystemFileAssociations\{}\shell\Pliego"
OFFICE = {"word_to_pdf": (".docx", ".doc", ".odt", ".rtf"), "excel_to_pdf": (".xlsx", ".xls", ".ods"),
          "ppt_to_pdf": (".pptx", ".ppt", ".odp"), "image_to_pdf": (".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp")}
PDF_VERBS = [("inicio", "Abrir en Pliego"), ("merge", "Unir"), ("compress", "Comprimir"), ("edit", "Editar"),
             ("sign", "Firmar"), ("protect", "Poner contraseña"), ("pdf_to_word", "Convertir a Word")]


def pythonw():
    exe = Path(sys.executable).with_name("pythonw.exe")
    return exe if exe.exists() else Path(sys.executable)


def start_command(port):
    return f'"{pythonw()}" "{ROOT / "app.py"}" {port} --no-browser'


def send_command(port, tool):
    return f'"{pythonw()}" "{ROOT / "send.py"}" {port} {tool} "%1"'


def read(path, name=""):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def write(path, **values):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, path) as key:
        for name, value in values.items():
            winreg.SetValueEx(key, "" if name == "default" else name, 0, winreg.REG_SZ, value)


def remove(path):
    """Delete a key with everything below it."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            children = [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])]
    except FileNotFoundError:
        return
    for child in children:
        remove(f"{path}\\{child}")
    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)


def state(port):
    """What is on. An entry left by a copy of Pliego in another folder counts as off."""
    return {"autostart": read(RUN, "Pliego") == start_command(port),
            "menu": read(SHELL.format(".pdf") + r"\shell\00\command") == send_command(port, PDF_VERBS[0][0])}


def set_autostart(on, port):
    if on:
        write(RUN, Pliego=start_command(port))
        return
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, "Pliego")
    except FileNotFoundError:
        pass


def set_menu(on, port):
    for ext in [".pdf", *(e for group in OFFICE.values() for e in group)]:
        remove(SHELL.format(ext))
    if on:
        icon = str(ROOT / "static" / "icon.ico")
        menu = SHELL.format(".pdf")
        write(menu, MUIVerb="Pliego", Icon=icon, SubCommands="", MultiSelectModel="Player")
        for i, (tool, label) in enumerate(PDF_VERBS):
            write(rf"{menu}\shell\{i:02}", MUIVerb=label, MultiSelectModel="Player")
            write(rf"{menu}\shell\{i:02}\command", default=send_command(port, tool))
        for tool, extensions in OFFICE.items():
            for ext in extensions:
                write(SHELL.format(ext), MUIVerb="Convertir a PDF con Pliego", Icon=icon, MultiSelectModel="Player")
                write(SHELL.format(ext) + r"\command", default=send_command(port, tool))
    if BASE == "Software":
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # Explorer reads the menu again.


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def _crypt(function, data):
    source, result = Blob(len(data), ctypes.create_string_buffer(data, len(data))), Blob()
    # 1: never show a dialog.
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise OSError("Windows could not process the protected data.")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(result.data, ctypes.c_void_p))


def protect(data):
    """Encrypt with a key that only this Windows user has."""
    return _crypt(ctypes.windll.crypt32.CryptProtectData, data)


def unprotect(data):
    return _crypt(ctypes.windll.crypt32.CryptUnprotectData, data)
