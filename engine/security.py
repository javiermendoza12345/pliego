"""Passwords, redaction and hidden data."""
import base64
import os
import re
from collections import Counter

import pikepdf

from engine.base import each, note, open_pdf, target, UserError
from engine.editing import apply_items


def protect(files, o, out):
    password = o.get("password") or ""
    if len(password) < 4:
        raise UserError("La contraseña debe tener al menos 4 caracteres.")
    allow = pikepdf.Permissions(extract=bool(o.get("copy")), print_lowres=bool(o.get("print", True)),
                                print_highres=bool(o.get("print", True)), modify_other=bool(o.get("modify")),
                                modify_annotation=bool(o.get("modify")), modify_assembly=bool(o.get("modify")),
                                modify_form=bool(o.get("modify")))
    result = []
    for path, name in files:
        open_pdf(path).close()
        dest = target(out, name, "_protegido")
        # Without a distinct owner password, permission limits could be lifted by any reader.
        owner = base64.b64encode(os.urandom(24)).decode()
        with pikepdf.open(path) as pdf:
            pdf.save(dest, encryption=pikepdf.Encryption(user=password, owner=owner, R=6, allow=allow))
        result.append(dest)
    return result


def unlock(files, o, out):
    result = []
    for path, name in files:
        dest = target(out, name, "_desbloqueado")
        try:
            with pikepdf.open(path, password=o.get("password") or "") as pdf:
                pdf.save(dest, encryption=False)
        except pikepdf.PasswordError:
            raise UserError(f"La contraseña de «{name}» no es correcta.") from None
        result.append(dest)
    return result


PATTERNS = {
    "email": r"[\w.+-]+@[\w-]+\.[\w.-]+",
    "phone": r"(?<!\d)(?:\+?\d{1,3}[ .-]?)?(?:\(?\d{2,4}\)?[ .-]?)\d{3,4}[ .-]?\d{4}(?!\d)",
    "card": r"(?<!\d)(?:\d[ -]?){12,15}\d(?!\d)",
    # Mexican identifiers. Check digits are not required: hiding too much is safer than too little.
    "curp": r"(?i)(?<!\w)[A-Z][AEIOUX][A-Z]{2}\d{6}[HMX][A-Z]{5}[A-Z\d]\d(?!\w)",
    "rfc": r"(?i)(?<!\w)[A-ZÑ&]{3,4}[ -]?\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])[ -]?[A-Z\d]{3}(?!\w)",
    "clabe": r"(?<!\d)(?:\d[ -]?){17}\d(?!\d)",
    "iban": r"(?i)(?<!\w)[A-Z]{2}\d{2}(?:[ -]?[A-Z\d]){11,30}(?!\w)",
}


def iban_part(text):
    """The longest prefix with valid control digits, since the match may run into the next words."""
    for end in range(len(text), 14, -1):
        code = re.sub(r"[ -]", "", text[:end]).upper()
        if len(code) >= 15 and text[end - 1] not in " -":
            if int("".join(str(int(c, 36)) for c in code[4:] + code[:4])) % 97 == 1:
                return text[:end]
    return None


def sensitive(text, kinds):
    found = set()
    for kind in kinds:
        hits = re.findall(PATTERNS[kind], text)
        found |= {p for p in map(iban_part, hits) if p} if kind == "iban" else set(hits)
    return found


def redact(files, o, out):
    items = o.get("items") or []
    terms = [t.strip() for t in (o.get("terms") or "").split(",") if t.strip()]
    kinds = [k for k in PATTERNS if o.get(k)]
    if not (items or terms or kinds):
        raise UserError("Marca zonas en la página, escribe palabras o elige datos que ocultar.")
    hits = 0

    def change(doc):
        nonlocal hits
        for page in doc:
            if page.rotation:
                page.remove_rotation()
            found = set(terms) | sensitive(page.get_text(), kinds)
            rects = [r for t in found if t.strip() for r in page.search_for(t)]
            hits += len(rects)
            for r in rects:
                page.add_redact_annot(r, fill=(0, 0, 0), cross_out=False)
            if rects:
                page.apply_redactions(images=2, graphics=2, text=0)
        if doc.name == str(files[0][0]):
            apply_items(doc, items)
        doc.set_metadata({})
        doc.del_xml_metadata()
    result = each(files, out, "_censurado", change)
    if not hits and not items:
        raise UserError("No se encontró ninguna coincidencia. Si es un escaneo, marca las zonas a mano.")
    if hits:
        note(out, f"Se ocultaron {hits} coincidencia(s). Revisa el resultado antes de compartirlo.")
    return result


def plain_jpeg(data):
    """Drop EXIF, XMP, IPTC and comments from a JPEG without touching its pixels."""
    if data[:2] != b"\xff\xd8":
        return data
    kept, i = [data[:2]], 2
    while i + 4 <= len(data) and data[i] == 0xFF and data[i + 1] != 0xDA:
        end = i + 2 + int.from_bytes(data[i + 2:i + 4], "big")
        if data[i + 1] not in (0xE1, 0xED, 0xFE):
            kept.append(data[i:end])
        i = end
    return b"".join(kept) + data[i:]


def clean_hidden(files, o, out):
    result, name_of = [], pikepdf.Name
    for path, name in files:
        open_pdf(path).close()
        counts = Counter()
        with pikepdf.open(path) as pdf:
            root = pdf.Root
            names = root.get("/Names", {})
            if o.get("metadata", True):
                counts["datos del documento"] = len(pdf.docinfo) + ("/Metadata" in root)
                del pdf.docinfo
                for key in ("/ID",):
                    if key in pdf.trailer:
                        del pdf.trailer[key]
                for obj in pdf.objects:
                    if not isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream)):
                        continue
                    for key in ("/Metadata", "/PieceInfo", "/LastModified"):
                        if key in obj:
                            del obj[key]
                    if isinstance(obj, pikepdf.Stream) and obj.get("/Filter") == name_of.DCTDecode:
                        raw = obj.read_raw_bytes()
                        plain = plain_jpeg(raw)
                        if len(plain) < len(raw):
                            obj.write(plain, filter=name_of.DCTDecode, decode_parms=obj.get("/DecodeParms"))
                            counts["fotos con datos ocultos"] += 1
            if o.get("attachments", True):
                if "/EmbeddedFiles" in names:
                    counts["archivos adjuntos"] += len(pdf.attachments)
                    del names["/EmbeddedFiles"]
                for holder in [root, *(p.obj for p in pdf.pages)]:
                    if "/AF" in holder:
                        del holder["/AF"]
            if o.get("scripts", True):
                if "/JavaScript" in names:
                    counts["programas incrustados"] += 1
                    del names["/JavaScript"]
                action = root.get("/OpenAction")
                if isinstance(action, pikepdf.Dictionary) and action.get("/S") != name_of.GoTo:
                    counts["programas incrustados"] += 1
                    del root["/OpenAction"]
                for holder in [root, *(p.obj for p in pdf.pages)]:
                    if "/AA" in holder:
                        counts["programas incrustados"] += 1
                        del holder["/AA"]
            for page in pdf.pages:
                if "/Thumb" in page:
                    del page["/Thumb"]
                kept = []
                for a in page.get("/Annots", []):
                    kind = a.get("/Subtype")
                    if kind == name_of.FileAttachment and o.get("attachments", True):
                        counts["archivos adjuntos"] += 1
                        continue
                    if kind not in (name_of.Link, name_of.Widget) and o.get("comments", True):
                        counts["comentarios y notas"] += kind != name_of.Popup
                        continue
                    if kind not in (name_of.Link, name_of.Widget) and o.get("metadata", True):
                        for key in ("/T", "/M", "/CreationDate"):
                            if key in a:
                                del a[key]
                    kept.append(a)
                if "/Annots" in page and len(kept) < len(page.Annots):
                    page.Annots = pdf.make_indirect(pikepdf.Array(kept))
            dest = target(out, name, "_limpio")
            pdf.save(dest)
        found = ", ".join(f"{n} {label}" for label, n in counts.items() if n)
        note(out, f"«{name}»: " + (f"se quitó {found}.\n" if found else "no tenía datos ocultos de los elegidos.\n"))
        result.append(dest)
    return result
