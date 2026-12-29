"""Differences between two documents."""
import difflib

import pymupdf

from engine.base import note, open_pdf, progress, save, target, UserError
from engine.editing import put_text


def compare(files, o, out):
    if len(files) != 2:
        raise UserError("Añade exactamente dos PDF para compararlos.")
    docs = [open_pdf(p) for p, _ in files]
    for d in docs:
        for page in d:
            if page.rotation:
                page.remove_rotation()
    mode = o.get("mode", "text")
    zones = visual_zones(docs) if mode != "text" else []
    words = [[(p.number, pymupdf.Rect(w[:4]), w[4]) for p in d for w in p.get_text("words", sort=True)] for d in docs]
    if mode == "visual":
        words = [[], []]
    elif not all(words) and mode == "text":
        raise UserError("Uno de los PDF no tiene texto. Pásalo antes por OCR o usa la comparación visual.")
    changes = 0
    match = difflib.SequenceMatcher(None, [w[2] for w in words[0]], [w[2] for w in words[1]],
                                    autojunk=max(map(len, words)) > 8000)
    for tag, a0, a1, b0, b1 in match.get_opcodes():
        if tag == "equal":
            continue
        changes += 1
        for doc, group, color in ((docs[0], words[0][a0:a1], (.9, .35, .2)), (docs[1], words[1][b0:b1], (.1, .65, .45))):
            for pno, rect, _ in group:
                doc[pno].draw_rect(rect, color=None, fill=color, fill_opacity=0.35)
    for i, side, rect in zones:
        docs[side][i].draw_rect(rect, color=(.55, .2, .75), width=1.6)
    report, gap, top = pymupdf.open(), 16, 44
    for i in range(max(d.page_count for d in docs)):
        size = [d[min(i, d.page_count - 1)].rect for d in docs]
        page = report.new_page(width=size[0].width + size[1].width + gap * 3, height=max(s.height for s in size) + top + gap)
        x = gap
        for side, (doc, s) in enumerate(zip(docs, size)):
            put_text(page, pymupdf.Rect(x, 14, x + s.width, 38), {"text": files[side][1], "bold": True, "size": 12})
            area = pymupdf.Rect(x, top, x + s.width, top + s.height)
            if i < doc.page_count:
                page.show_pdf_page(area, doc, i)
            page.draw_rect(area, color=(.7, .75, .78), width=.7)
            x += s.width + gap
    dest = save(report, target(out, "comparacion.pdf"))
    lines = []
    if mode != "visual":
        lines.append("Los textos son idénticos." if not changes else
                     f"{changes} diferencia(s). Naranja: solo en el primero. Verde: solo en el segundo.")
    if mode != "text":
        pages = sorted({i + 1 for i, _, _ in zones})
        lines.append("Las páginas se ven iguales." if not zones else
                     f"Cambios visuales en la(s) página(s) {', '.join(map(str, pages))}, marcados con un recuadro morado.")
    lengths = [d.page_count for d in docs]
    if lengths[0] != lengths[1]:
        lines.append(f"El primero tiene {lengths[0]} páginas y el segundo {lengths[1]}.")
    note(out, "\n".join(lines))
    return [dest]


def visual_zones(docs, dpi=100):
    """Compare rendered pages. Returns [(page, document index, rect)] around each change."""
    import cv2
    import numpy as np
    zones, k = [], 72 / dpi
    total = min(d.page_count for d in docs)
    for i in range(total):
        progress(f"Comparando página {i + 1} de {total}")
        shots = []
        for d in docs:
            pix = d[i].get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB)
            shots.append(np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3))
        h, w = (max(s.shape[n] for s in shots) for n in (0, 1))
        shots = [cv2.copyMakeBorder(s, 0, h - s.shape[0], 0, w - s.shape[1], cv2.BORDER_CONSTANT, value=(255,) * 3)
                 for s in shots]
        # The blur ignores tiny antialiasing differences.
        diff = cv2.absdiff(*(cv2.GaussianBlur(s, (3, 3), 0) for s in shots)).max(axis=2)
        mask = cv2.dilate((diff > 28).astype("uint8"), np.ones((13, 13), np.uint8))
        for c in cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
            x, y, cw, ch = cv2.boundingRect(c)
            for side in (0, 1):
                rect = pymupdf.Rect(x * k, y * k, (x + cw) * k, (y + ch) * k) & docs[side][i].rect
                if not rect.is_empty:
                    zones.append((i, side, rect))
    return zones
