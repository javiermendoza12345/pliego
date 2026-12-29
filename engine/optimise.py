"""Compress, repair and recognise text."""
import shutil

import pikepdf
import pymupdf

from engine.base import invisible_text, note, number, open_pdf, progress, save, target, UserError

LEVELS = {"low": (200, 85), "medium": (144, 70), "high": (96, 45)}
# From gentle to strong, used when the user asks for a maximum size.
LADDER = [(220, 88), (200, 82), (170, 75), (144, 68), (120, 58), (96, 45), (72, 35), (50, 25)]


def shrink(path, dest, dpi, quality, gray):
    doc = open_pdf(path)
    doc.rewrite_images(dpi_threshold=dpi + 10, dpi_target=dpi, quality=quality, set_to_gray=gray)
    try:
        doc.subset_fonts()
    except Exception:
        pass  # Some fonts cannot be subset; the file is still valid.
    doc.save(dest, garbage=4, deflate=True, use_objstms=1)
    doc.close()
    if dest.stat().st_size >= path.stat().st_size and not gray:
        shutil.copyfile(path, dest)  # Already optimal: never return a bigger file.
    return dest.stat().st_size


def compress(files, o, out):
    result, gray = [], bool(o.get("gray"))
    for path, name in files:
        dest = target(out, name, "_comprimido")
        if o.get("level") != "target":
            shrink(path, dest, *LEVELS[o.get("level", "medium")], gray)
        else:
            limit = number(o.get("target"), 0.01, 10000, "Tamaño máximo") * 1024 * 1024
            if path.stat().st_size <= limit and not gray:
                open_pdf(path).close()
                shutil.copyfile(path, dest)
            else:
                compress_to(path, dest, limit, gray)
                if dest.stat().st_size > limit:
                    note(out, f"«{name}» no baja de {dest.stat().st_size / 1048576:.2f} MB sin perder texto. "
                              "Prueba a dividirlo o a pasarlo a escala de grises.\n")
        result.append(dest)
    return result


def compress_to(path, dest, limit, gray):
    """Find the gentlest compression that fits, trying about three of the eight steps."""
    low, high, best = 0, len(LADDER) - 1, None
    trial = dest.with_suffix(".trial")
    while low <= high:
        mid = (low + high) // 2
        progress(f"Buscando la mejor calidad que quepa, intento con {LADDER[mid][0]} ppp")
        size = shrink(path, trial, *LADDER[mid], gray)
        if size <= limit:
            best, high = size, mid - 1
            trial.replace(dest)
        else:
            low = mid + 1
            if best is None:
                trial.replace(dest)  # Keep the strongest attempt in case nothing fits.
    trial.unlink(missing_ok=True)


def repair(files, o, out):
    result = []
    for path, name in files:
        dest = target(out, name, "_reparado")
        try:
            doc = pymupdf.open(path, filetype="pdf")
            if doc.needs_pass:
                raise UserError("El PDF tiene contraseña. Desbloquéalo primero.")
            if not doc.page_count:
                raise ValueError("no pages")
            save(doc, dest)
        except UserError:
            raise
        except Exception:
            try:
                with pikepdf.open(path) as pdf:
                    if not len(pdf.pages):
                        raise ValueError("no pages")
                    pdf.save(dest)
            except Exception as e:
                raise UserError(f"«{name}» está demasiado dañado para recuperarlo.") from e
        result.append(dest)
    return result


_ocr = None


def ocr_engine():
    global _ocr
    if _ocr is None:
        from rapidocr import RapidOCR
        _ocr = RapidOCR()
    return _ocr


def ocr_page(page, dpi=200):
    """Return [(rect in unrotated page space, text)] recognised on the page."""
    import numpy as np
    pix = page.get_pixmap(dpi=dpi)
    img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, 2::-1]
    res = ocr_engine()(np.ascontiguousarray(img))
    if res.boxes is None:
        return []
    k = 72 / dpi
    return [(pymupdf.Rect(b[:, 0].min() * k, b[:, 1].min() * k, b[:, 0].max() * k, b[:, 1].max() * k), t)
            for b, t in zip(np.asarray(res.boxes), res.txts)]


def ocr(files, o, out):
    result = []
    for path, name in files:
        doc, lines = open_pdf(path), []
        for page in doc:
            progress(f"Página {page.number + 1} de {doc.page_count}")
            if page.get_text().strip() and not o.get("force"):
                lines.append(page.get_text())
                continue
            if page.rotation:
                page.remove_rotation()
            found = ocr_page(page)
            invisible_text(page, found)
            lines.append("\n".join(t for _, t in found))
        result.append(save(doc, target(out, name, "_ocr")))
        if o.get("txt"):
            txt = target(out, name, "_ocr", ".txt")
            txt.write_text("\n\n".join(lines), encoding="utf-8")
            result.append(txt)
    return result
