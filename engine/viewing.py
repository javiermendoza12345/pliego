"""What the interface shows of a PDF: page sizes, images, text lines and form fields."""
import pymupdf

from engine.base import UserError


def info(path):
    try:
        with pymupdf.open(path) as doc:
            if doc.needs_pass:
                return {"locked": True, "pages": [], "toc": []}
            return {"locked": False, "pages": [[p.rect.width, p.rect.height] for p in doc], "toc": doc.get_toc()}
    except Exception:
        raise UserError("No se pudo leer el PDF. Prueba con «Reparar».") from None


def page_of(doc, number):
    if doc.needs_pass or not 0 <= number < doc.page_count:
        raise LookupError("Página no disponible.")
    return doc[number]


def page_png(path, number, width):
    with pymupdf.open(path) as doc:
        page = page_of(doc, number)
        k = max(40, min(width, 2400)) / page.rect.width
        return page.get_pixmap(matrix=pymupdf.Matrix(k, k)).tobytes("png")


def content(path, number):
    """Text lines and form fields of a page, in displayed coordinates."""
    with pymupdf.open(path) as doc:
        page, lines, fields = page_of(doc, number), [], []
        for block in page.get_text("dict")["blocks"]:
            for line in block.get("lines", []):
                text = "".join(s["text"] for s in line["spans"])
                if text.strip():
                    s, r = line["spans"][0], pymupdf.Rect(line["bbox"]) * page.rotation_matrix
                    lines.append({"box": list(r), "text": text, "size": s["size"], "bold": bool(s["flags"] & 16),
                                  "font": "mono" if s["flags"] & 8 else "serif" if s["flags"] & 4 else "sans",
                                  "color": f"#{s['color'] & 0xFFFFFF:06x}"})
        for f in page.widgets():
            fields.append({"id": f.xref, "box": list(f.rect * page.rotation_matrix), "name": f.field_name,
                           "type": f.field_type_string, "choices": f.choice_values,
                           "value": f.field_value, "multiline": bool((f.field_flags or 0) & 4096)})
    return {"lines": lines, "fields": fields}
