"""Sends one file from the Explorer menu to Pliego, starting it when needed.

Usage: send.py PORT TOOL PATH. Explorer runs it once per selected file, so it only uses light modules.
"""
import ctypes
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


def send(port, tool, path):
    data = json.dumps({"tool": tool, "path": path}).encode()
    request = urllib.request.Request(f"http://127.0.0.1:{port}/api/inbox", data, {"Content-Type": "application/json"})
    # No proxy: the request never leaves this computer.
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=30):
        pass


def warn(text):
    ctypes.windll.user32.MessageBoxW(None, text, "Pliego", 0x30)


def main():
    port, tool, path = sys.argv[1:4]
    mutex, end = None, time.time() + 60
    while time.time() < end:
        try:
            return send(port, tool, path)
        except urllib.error.HTTPError as e:
            return warn(json.loads(e.read() or b"{}").get("detail") or "No se pudo abrir el archivo.")
        except OSError:
            if mutex is None:
                # Several files at once: only the first process starts the server.
                kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                mutex = kernel.CreateMutexW(None, False, f"Pliego-{port}")
                if ctypes.get_last_error() != 183:  # ERROR_ALREADY_EXISTS
                    subprocess.Popen([sys.executable, str(Path(__file__).with_name("app.py")), port, "--no-browser"],
                                     creationflags=subprocess.CREATE_NO_WINDOW)
            time.sleep(.4)
    warn("Pliego no arrancó. Ábrelo desde el escritorio y repite.")


if __name__ == "__main__":
    main()
