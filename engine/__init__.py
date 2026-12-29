"""PDF operations. Every operation has the signature op(files, opts, out) -> list[Path].

`files` is a list of (path, display_name). Runs inside worker processes because
MuPDF is not thread-safe.
"""
from engine.base import DATA, NO_WINDOW, UserError, chromium, download, find_program, progress, soffice
from engine.catalogue import TOOLS, run
from engine.signing import self_signed
from engine.to_pdf import office_pdf

__all__ = ["DATA", "NO_WINDOW", "TOOLS", "UserError", "chromium", "download", "find_program", "office_pdf",
           "progress", "run", "self_signed", "soffice"]
