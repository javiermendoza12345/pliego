"""Change what a page shows."""
import base64
import html
import io
import math
import re

import pymupdf

from engine.base import each, is_latin, number, parse_pages, rgb, UserError
from engine.to_pdf import normal_image


def grid_position(where, box, w, h, margin):
    v, _, hz = where.partition("-")
    x = {"left": margin, "center": (box.width - w) / 2, "right": box.width - w - margin}[hz]
    y = {"top": margin, "middle": (box.height - h) / 2, "bottom": box.height - h - margin}[v]
    return x, y


def watermark(files, o, out):
    kind = o.get("kind", "text")
    opacity = number(o.get("opacity", 30), 1, 100, "Opacidad") / 100
    angle = number(o.get("angle", 45), -360, 360, "Ángulo")
    from PIL import Image
    if kind == "image":
        if not o.get("image"):
            raise UserError("Elige la imagen de la marca de agua.")
        stamp = Image.open(o["image"]).convert("RGBA")
        k = number(o.get("size", 48), 4, 400, "Tamaño") * 4 / stamp.width
        w0, h0 = stamp.width * k, stamp.height * k
        stamp.putalpha(stamp.getchannel("A").point(lambda a: int(a * opacity)))
        buf = io.BytesIO()
        stamp.rotate(angle, expand=True, resample=Image.BICUBIC).save(buf, "PNG")
        data = buf.getvalue()
    else:
        text = (o.get("text") or "").strip()
        if not text:
            raise UserError("Escribe el texto de la marca de agua.")
        size = number(o.get("size", 48), 4, 400, "Tamaño")
        font = "hebo" if is_latin(text) else "china-s"
        w0, h0 = pymupdf.get_text_length(text, fontname=font, fontsize=size), size
    rad = math.radians(angle)
    w = abs(w0 * math.cos(rad)) + abs(h0 * math.sin(rad))
    h = abs(w0 * math.sin(rad)) + abs(h0 * math.cos(rad))

    def change(doc):
        xref = 0
        for i in parse_pages(o.get("pages"), doc.page_count):
            page = doc[i]
            if page.rotation:
                page.remove_rotation()
            if o.get("position") == "mosaic":
                spots = [(x, y) for y in range(10, int(page.rect.height), int(h + 60))
                         for x in range(10, int(page.rect.width), int(w + 60))]
            else:
                spots = [grid_position(o.get("position", "middle-center"), page.rect, w, h, 24)]
            over = o.get("layer", "over") == "over"
            for x, y in spots:
                if kind == "image":
                    xref = page.insert_image((x, y, x + w, y + h), stream=None if xref else data, xref=xref, overlay=over)
                else:
                    mid = pymupdf.Point(x + w / 2, y + h / 2)
                    page.insert_text(mid + (-w0 / 2, size * 0.35), text, fontsize=size, fontname=font,
                                     color=rgb(o.get("color")), fill_opacity=opacity, overlay=over,
                                     morph=(mid, pymupdf.Matrix(angle)))
    return each(files, out, "_marca", change)


def page_numbers(files, o, out):
    start = int(number(o.get("start", 1), 0, 1000000, "Número inicial"))
    size = number(o.get("size", 11), 4, 72, "Tamaño")
    template = o.get("template") or "{n}"

    def change(doc):
        pages = parse_pages(o.get("pages"), doc.page_count)
        for k, i in enumerate(pages):
            page = doc[i]
            if page.rotation:
                page.remove_rotation()
            text = template.replace("{n}", str(start + k)).replace("{total}", str(start + len(pages) - 1))
            w = pymupdf.get_text_length(text, fontsize=size)
            x, y = grid_position(o.get("position", "bottom-center"), page.rect, w, size, 26)
            page.insert_text((x, y + size * 0.8), text, fontsize=size, color=rgb(o.get("color")))
    return each(files, out, "_numerado", change)


def crop(files, o, out):
    box = o.get("box")
    if not box:
        raise UserError("Dibuja en la página el área que quieres conservar.")

    def change(doc):
        pages = range(doc.page_count) if o.get("all", True) else [int(box["page"])]
        for i in pages:
            page = doc[i]
            if page.rotation:
                page.remove_rotation()
            r = page.rect
            area = pymupdf.Rect(box["x"] * r.width, box["y"] * r.height, (box["x"] + box["w"]) * r.width,
                                (box["y"] + box["h"]) * r.height) & r
            if area.width < 5 or area.height < 5:
                raise UserError("El área de recorte es demasiado pequeña.")
            page.set_cropbox((area + (page.cropbox.x0, page.cropbox.y0) * 2) & page.mediabox)
    return each(files, out, "_recorte", change)


def data_url(value):
    m = re.fullmatch(r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)", value or "")
    if not m:
        raise UserError("Una imagen insertada no es válida.")
    return next(normal_image(io.BytesIO(base64.b64decode(m[2]))))


def put_text(page, rect, item):
    """Write text that keeps its size, using HTML layout for full Unicode support."""
    weight = "bold" if item.get("bold") else "normal"
    family = {"serif": "serif", "mono": "monospace"}.get(item.get("font"), "sans-serif")
    r, g, b = (int(c * 255) for c in rgb(item.get("color")))
    css = (f"* {{font-family:{family};font-size:{float(item.get('size', 12))}px;font-weight:{weight};"
           f"color:rgb({r},{g},{b});margin:0;padding:0;line-height:1.2}}")
    body = html.escape(item.get("text", "")).replace("\n", "<br>")
    # A div is used because paragraphs keep a default margin that shifts and shrinks the text.
    page.insert_htmlbox(rect, f"<div>{body}</div>", css=css + "body {margin:0}", scale_low=0.3)


def apply_items(doc, items):
    by_page = {}
    for it in items:
        by_page.setdefault(int(it["page"]), []).append(it)
    for pno, group in by_page.items():
        page = doc[pno]
        if page.rotation:
            page.remove_rotation()
        box = lambda it: pymupdf.Rect(it["x"], it["y"], it["x"] + it["w"], it["y"] + it["h"])
        # Secure redactions and replaced text go first so new content is not erased.
        secure = [it for it in group if it["type"] == "redact"]
        for it in secure:
            page.add_redact_annot(box(it), fill=rgb(it.get("color")), cross_out=False)
        if secure:
            page.apply_redactions(images=2, graphics=2, text=0)
        replaced = [it for it in group if it["type"] == "replace"]
        for it in replaced:
            r = box(it)
            # Shrink vertically so neighbouring lines are untouched.
            page.add_redact_annot(r + (0, r.height * 0.2, 0, -r.height * 0.2), fill=False, cross_out=False)
        if replaced:
            page.apply_redactions(images=0, graphics=0, text=0)
        for it in group:
            kind, r = it["type"], box(it)
            color, width = rgb(it.get("color")), float(it.get("stroke", 2))
            if kind == "replace" and it.get("text"):
                put_text(page, pymupdf.Rect(r.x0, r.y0, max(r.x1 + 4, page.rect.width - 18), r.y1 + 3), it)
            elif kind == "text" and it.get("text"):
                put_text(page, r, it)
            elif kind == "rect":
                page.draw_rect(r, color=color, width=width)
            elif kind == "oval":
                page.draw_oval(r, color=color, width=width)
            elif kind == "white":
                page.draw_rect(r, color=None, fill=(1, 1, 1))
            elif kind == "highlight":
                page.draw_rect(r, color=None, fill=color, fill_opacity=0.35)
            elif kind in ("ink", "line") and len(it.get("points", [])) > 1:
                page.draw_polyline([pymupdf.Point(*p) for p in it["points"]], color=color, width=width,
                                   lineCap=1, lineJoin=1)
            elif kind == "image":
                page.insert_image(r, stream=data_url(it["data"]))
            elif kind.startswith("field_"):
                w = pymupdf.Widget()
                w.rect, w.field_name = r, it.get("name") or f"campo_{pno + 1}_{int(r.x0)}_{int(r.y0)}"
                w.border_color, w.border_width, w.text_fontsize = (0.4, 0.45, 0.5), 1, 0
                if kind == "field_check":
                    w.field_type, w.field_value = pymupdf.PDF_WIDGET_TYPE_CHECKBOX, False
                elif kind == "field_list":
                    w.field_type = pymupdf.PDF_WIDGET_TYPE_COMBOBOX
                    w.choice_values = [c.strip() for c in (it.get("choices") or "").split(",") if c.strip()] or ["Opción 1"]
                    w.field_value = w.choice_values[0]
                else:
                    w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
                page.add_widget(w)


def edit(files, o, out):
    if not o.get("items"):
        raise UserError("Todavía no has hecho ningún cambio en la página.")
    return each(files[:1], out, "_editado", lambda d: apply_items(d, o["items"]))


def forms(files, o, out):
    values = {int(k): v for k, v in (o.get("values") or {}).items()}

    def change(doc):
        for page in doc:
            for w in page.widgets():
                if w.xref in values:
                    w.field_value = values[w.xref]
                    w.update()
        apply_items(doc, o.get("items") or [])
        if o.get("flatten"):
            doc.bake()
    return each(files[:1], out, "_formulario", change)
