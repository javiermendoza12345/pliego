"""PDF/A validation with veraPDF, the reference validator. Needs Java."""
import json
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from engine import DATA, NO_WINDOW, UserError, download, find_program, progress

URL = "https://software.verapdf.org/rel/1.28/verapdf-greenfield-1.28.2-installer.zip"
DIGEST = "d1693a5f0bf0997180f6d97e8a5568b0cf39e27eee338d439c8adb58435c1e89"
FOLDER = DATA / "verapdf"
PANEL = "com.izforge.izpack.panels"


def java():
    exe = find_program(["java"], ["Java/latest/bin/java.exe"])
    if not exe:
        raise UserError("La comprobación con veraPDF necesita Java. Instálalo y vuelve a intentarlo.")
    return exe


def program():
    """Path of the veraPDF jar, installing it inside the data folder the first time."""
    jar = next(FOLDER.glob("bin/greenfield-apps-*.jar"), None)
    if jar:
        return jar
    exe = java()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp)
        download(URL, tmp / "v.zip", "Descargando veraPDF", DIGEST)
        progress("Instalando veraPDF")
        with zipfile.ZipFile(tmp / "v.zip") as z:
            z.extractall(tmp)
        (tmp / "auto.xml").write_text(
            f'<?xml version="1.0" encoding="UTF-8"?><AutomatedInstallation langpack="eng">'
            f'<{PANEL}.htmlhello.HTMLHelloPanel id="welcome"/><{PANEL}.target.TargetPanel id="install_dir">'
            f'<installpath>{escape(FOLDER.as_posix())}</installpath></{PANEL}.target.TargetPanel>'
            f'<{PANEL}.packs.PacksPanel id="sdk_pack_select"><pack index="0" name="veraPDF GUI" selected="true"/>'
            f'<pack index="1" name="veraPDF Batch files" selected="true"/></{PANEL}.packs.PacksPanel>'
            f'<{PANEL}.install.InstallPanel id="install"/><{PANEL}.finish.FinishPanel id="finish"/>'
            "</AutomatedInstallation>", encoding="utf-8")
        installer = next(tmp.glob("*/verapdf-izpack-installer-*.jar"))
        subprocess.run([exe, "-jar", str(installer), str(tmp / "auto.xml")], capture_output=True, timeout=180,
                       creationflags=NO_WINDOW)
    jar = next(FOLDER.glob("bin/greenfield-apps-*.jar"), None)
    if not jar:
        shutil.rmtree(FOLDER, ignore_errors=True)
        raise UserError("No se pudo instalar veraPDF.")
    return jar


def check(path):
    """Validate one file. Returns {ok, profile, failures: [(clause, description, times)]}."""
    jar = program()
    progress("Comprobando con veraPDF")
    done = subprocess.run([java(), "-cp", str(jar), "org.verapdf.apps.GreenfieldCliWrapper", "--format", "json",
                           "-f", "0", str(path)], capture_output=True, timeout=600, creationflags=NO_WINDOW)
    try:
        job = json.loads(done.stdout.decode("utf-8", "replace"))["report"]["jobs"][0]
        found = job["validationResult"]
        found = found[0] if isinstance(found, list) else found
        rules = found["details"]["ruleSummaries"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise UserError("veraPDF no pudo analizar el archivo. Puede estar dañado o tener contraseña.") from None
    return {"ok": bool(found["compliant"]), "profile": found["profileName"].replace(" validation profile", ""),
            "failures": [(r.get("clause", ""), r.get("description", ""), r.get("failedChecks", 0)) for r in rules]}
