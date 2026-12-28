"""Watched folders: every new file gets a saved workflow applied.

Original files are never moved or changed. Results go to a subfolder.
"""
import json
import logging
import shutil
import threading
import time
from collections import deque
from pathlib import Path

RESULTS = "Pliego - Listos"
log = logging.getLogger("pliego")


class Watcher:
    """`launch(flow_name, path, done)` starts a job; done(paths, error) gets its result.

    launch returns False when the flow does not accept that file type.
    """

    def __init__(self, store, launch):
        self.store, self.launch = store, launch
        self.lock, self.history = threading.RLock(), deque(maxlen=30)
        self.busy, self.pending, self.stopped = None, {}, threading.Event()
        try:
            self.items = json.loads(store.read_text(encoding="utf-8")) if store.exists() else []
        except (ValueError, OSError):
            log.warning("The list of watched folders could not be read.")
            self.items = []

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def save(self):
        self.store.parent.mkdir(exist_ok=True)
        draft = self.store.with_suffix(".tmp")
        draft.write_text(json.dumps(self.items, ensure_ascii=False, indent=1), encoding="utf-8")
        draft.replace(self.store)

    def state(self):
        with self.lock:
            return {"folders": [{"folder": i["folder"], "flow": i["flow"], "found": Path(i["folder"]).is_dir()}
                                for i in self.items],
                    "busy": self.busy and Path(self.busy[1]).name, "history": list(self.history)}

    def add(self, folder, flow):
        with self.lock:
            # Files already in the folder are left alone: only new ones are processed.
            seen = {p.name: self._mark(p) for p in self._files(folder)}
            self.items = [i for i in self.items if i["folder"].casefold() != str(folder).casefold()]
            self.items.append({"folder": str(folder), "flow": flow, "seen": seen})
            self.save()

    def remove(self, folder):
        with self.lock:
            self.items = [i for i in self.items if i["folder"] != folder]
            self.save()

    @staticmethod
    def _files(folder):
        try:
            return [p for p in sorted(Path(folder).iterdir()) if p.is_file() and not p.name.startswith((".", "~"))]
        except OSError:
            return []  # Disconnected drive or missing permission: try again later.

    @staticmethod
    def _mark(path):
        try:
            s = path.stat()
            return [s.st_size, s.st_mtime_ns]
        except OSError:
            return None

    def _loop(self):
        while not self.stopped.wait(2):
            try:
                self.scan()
            except Exception:
                log.exception("Watched folder scan failed")

    def scan(self):
        """Start at most one job, so the interface always has a free worker."""
        with self.lock:
            if self.busy:
                return
            for item in self.items:
                files = self._files(item["folder"])
                if files:
                    # Forget deleted files so the list does not grow forever.
                    names = {p.name for p in files}
                    item["seen"] = {k: v for k, v in item["seen"].items() if k in names}
                for path in files:
                    mark = self._mark(path)
                    if mark is None or item["seen"].get(path.name) == mark:
                        continue
                    if self.pending.get(str(path)) != mark or not mark[0]:
                        self.pending[str(path)] = mark  # Still being copied: wait until it stops changing.
                        continue
                    try:
                        with open(path, "rb"):
                            pass
                    except OSError:
                        continue
                    del self.pending[str(path)]
                    self.busy = (item["folder"], str(path), mark)
                    break
                if self.busy:
                    break
            else:
                return
            flow = item["flow"]
        try:
            started = self.launch(flow, path, self._finished)
        except Exception as e:
            self._finished([], str(getattr(e, "detail", None) or e))
            return
        if not started:
            self._seen()

    def _seen(self):
        with self.lock:
            folder, path, mark = self.busy
            for item in self.items:
                if item["folder"] == folder:
                    item["seen"][Path(path).name] = mark
            self.busy = None
            self.save()

    def _finished(self, paths, error):
        folder, source, _ = self.busy
        name, made = Path(source).name, []
        try:
            target = Path(folder) / RESULTS
            target.mkdir(exist_ok=True)
            for p in map(Path, paths):
                dest, n = target / p.name, 2
                while dest.exists():
                    dest, n = target / f"{p.stem} ({n}){p.suffix}", n + 1
                shutil.copyfile(p, dest)
                made.append(dest.name)
            if error:
                (target / f"{name} - error.txt").write_text(error, encoding="utf-8")
        except OSError:
            log.exception("Could not write the results of a watched folder")
            error = "No se pudo escribir en la carpeta."
        with self.lock:
            self.history.appendleft({"file": name, "time": time.strftime("%H:%M"), "made": made, "error": error})
        self._seen()
