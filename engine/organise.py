"""Merge, split, reorder and bookmark pages."""
import re
from pathlib import Path

import pymupdf

from engine.base import each, number, open_pdf, parse_pages, save, target, UserError


def merge(files, o, out):
    if len(files) < 2:
        raise UserError("Añade al menos dos PDF para unirlos.")
    doc, toc = pymupdf.open(), []
    for path, name in files:
        src = open_pdf(path)
        start = doc.page_count
        toc.append([1, Path(name).stem, start + 1])
        toc += [[lvl + 1, title, page + start] for lvl, title, page in src.get_toc() if page > 0]
        doc.insert_pdf(src)
    if o.get("bookmarks", True):
        doc.set_toc(toc)
    return [save(doc, target(out, "unido.pdf"))]


def split(files, o, out):
    result, mode = [], o.get("mode", "ranges")
    for path, name in files:
        doc = open_pdf(path)
        total = doc.page_count
        if mode == "ranges":
            groups = [parse_pages(p, total) for p in (o.get("ranges") or "").split(",") if p.strip()]
            if not groups:
                raise UserError("Escribe los rangos, por ejemplo: 1-3,4-6")
        elif mode == "every":
            n = int(number(o.get("every"), 1, 10000, "Páginas por archivo"))
            groups = [list(range(i, min(i + n, total))) for i in range(0, total, n)]
        elif mode == "bookmarks":
            starts = sorted({0} | {p - 1 for lvl, _, p in doc.get_toc() if lvl == 1 and p > 0})
            if len(starts) < 2:
                raise UserError("El PDF no tiene marcadores suficientes para dividirlo.")
            groups = [list(range(a, b)) for a, b in zip(starts, starts[1:] + [total])]
        else:
            limit = number(o.get("size"), 0.05, 10000, "Tamaño máximo") * 1024 * 1024
            groups, used = [], 0
            for i in range(total):
                one = pymupdf.open()
                one.insert_pdf(doc, from_page=i, to_page=i)
                weight = len(one.tobytes(garbage=3, deflate=True))
                if not groups or used + weight > limit:
                    groups.append([])
                    used = 0
                groups[-1].append(i)
                used += weight
        for pages in groups:
            part = pymupdf.open(path)
            part.select(pages)
            label = f"_{pages[0] + 1}" + (f"-{pages[-1] + 1}" if len(pages) > 1 else "")
            result.append(save(part, target(out, name, label)))
    return result


def extract_pages(files, o, out):
    if not (o.get("pages") or "").strip():
        raise UserError("Indica qué páginas quieres extraer.")
    return each(files, out, "_extraido", lambda d: d.select(parse_pages(o["pages"], d.page_count)))


def remove_pages(files, o, out):
    if not (o.get("pages") or "").strip():
        raise UserError("Indica qué páginas quieres quitar.")

    def change(doc):
        drop = set(parse_pages(o["pages"], doc.page_count))
        keep = [i for i in range(doc.page_count) if i not in drop]
        if not keep:
            raise UserError("No puedes quitar todas las páginas.")
        doc.select(keep)
    return each(files, out, "_recortado", change)


def organize(files, o, out):
    plan = o.get("plan") or []
    if not plan:
        raise UserError("El documento quedaría vacío.")
    sources, doc = [open_pdf(p) for p, _ in files], pymupdf.open()
    for step in plan:
        if step.get("blank"):
            size = doc[-1].rect if doc.page_count else pymupdf.paper_rect("a4")
            doc.new_page(width=size.width, height=size.height)
            continue
        src, pno = sources[int(step["f"])], int(step["p"])
        doc.insert_pdf(src, from_page=pno, to_page=pno)
        page = doc[-1]
        page.set_rotation((page.rotation + int(step.get("rot", 0))) % 360)
    return [save(doc, target(out, files[0][1], "_organizado"))]


def rotate(files, o, out):
    def change(doc):
        for i in parse_pages(o.get("pages"), doc.page_count):
            doc[i].set_rotation((doc[i].rotation + int(o.get("angle", 90))) % 360)
    return each(files, out, "_girado", change)


def bookmarks(files, o, out):
    rows = o.get("rows")
    if rows is None:
        raise UserError("Espera a que se cargue el índice del documento.")

    def change(doc):
        old, toc = doc.get_toc(simple=False), []
        for i, r in enumerate(rows, 1):
            title = re.sub(r"\s+", " ", str(r.get("title", ""))).strip()[:300]
            if not title:
                raise UserError(f"El marcador {i} no tiene título.")
            page = int(number(r.get("page"), 1, doc.page_count, f"Página de «{title}»"))
            # The first level is 1 and a child can only be one level deeper than its parent.
            level = max(1, min(int(r.get("level", 1)), toc[-1][0] + 1 if toc else 1))
            src = r.get("src")
            exact = old[src] if isinstance(src, int) and 0 <= src < len(old) else None
            # Untouched destinations keep their exact position inside the page.
            toc.append([level, title, page] + ([exact[3]] if exact and exact[2] == page else []))
        doc.set_toc(toc)
    return each(files[:1], out, "_marcadores", change)
