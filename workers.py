"""A small process pool whose running jobs can be cancelled.

The standard ProcessPoolExecutor cannot stop a job that already started. Here each
worker process has a manager thread, so cancelling kills that process and its
children (LibreOffice, browser, Java) and starts a fresh worker.
"""
import multiprocessing
import queue
import threading
import traceback

import psutil

CONTEXT = multiprocessing.get_context("spawn")


class Cancelled(Exception):
    pass


class JobError(Exception):
    """A failure whose message can be shown to the user."""


class Crash(Exception):
    """An unexpected failure; the text is a traceback for the log."""


def serve(pipe):
    """Worker process: run tasks until the server goes away."""
    import engine
    while True:
        try:
            task = pipe.recv()
        except (EOFError, KeyboardInterrupt):
            return
        try:
            answer = ("ok", engine.run(*task))
        except engine.UserError as e:
            answer = ("user", str(e))
        except BaseException:
            answer = ("crash", traceback.format_exc())
        try:
            pipe.send(answer)
        except OSError:
            return


def kill_tree(pid):
    try:
        root = psutil.Process(pid)
        family = root.children(recursive=True) + [root]
    except psutil.NoSuchProcess:
        return
    for p in family:
        try:
            p.kill()
        except psutil.Error:
            pass  # Already gone.
    psutil.wait_procs(family, timeout=5)


class Ticket:
    def __init__(self, task, done, exclusive):
        self.task, self.done, self.exclusive = task, done, exclusive
        self.started = self.cancelled = False


class Pool:
    def __init__(self, size=2):
        self.queue, self.lock, self.heavy = queue.Queue(), threading.Lock(), threading.Lock()
        self.running, self.closed = {}, False  # ticket -> process
        for _ in range(size):
            threading.Thread(target=self._manage, daemon=True).start()

    def submit(self, task, done, exclusive=False):
        """Queue a task. done(result, error) is called once, from a manager thread.

        Exclusive tasks never overlap: two language models would not fit in memory.
        """
        ticket = Ticket(task, done, exclusive)
        self.queue.put(ticket)
        return ticket

    def cancel(self, ticket):
        with self.lock:
            ticket.cancelled = True
            process = self.running.get(ticket)
        if process:
            kill_tree(process.pid)

    def close(self):
        self.closed = True
        with self.lock:
            active = list(self.running.values())
        for process in active:
            kill_tree(process.pid)

    def _manage(self):
        process = pipe = None
        while not self.closed:
            if process is None or not process.is_alive():
                pipe, remote = CONTEXT.Pipe()
                process = CONTEXT.Process(target=serve, args=(remote,), daemon=False)
                process.start()
                remote.close()
            try:
                ticket = self.queue.get(timeout=1)
            except queue.Empty:
                continue
            if ticket.exclusive:
                self.heavy.acquire()
            try:
                result, error = self._run(ticket, process, pipe)
            finally:
                if ticket.exclusive:
                    self.heavy.release()
            if isinstance(error, (Cancelled, Crash)):
                process.join(0.2)  # Notice a killed process before reusing it.
            ticket.done(result, error)
        if pipe:
            pipe.close()  # The idle worker sees the end of the pipe and exits.

    def _run(self, ticket, process, pipe):
        with self.lock:
            if ticket.cancelled:
                return None, Cancelled()
            self.running[ticket] = process
            ticket.started = True
        try:
            pipe.send(ticket.task)
            kind, value = pipe.recv()
        except (EOFError, OSError):
            process.join(5)
            kind, value = "crash", "The worker process ended unexpectedly."
        finally:
            with self.lock:
                del self.running[ticket]
        if ticket.cancelled:
            return None, Cancelled()
        return (value, None) if kind == "ok" else (None, (JobError if kind == "user" else Crash)(value))
