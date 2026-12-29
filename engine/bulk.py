"""Fill one form many times and name files after their contents."""
import csv
import io
import re
import shutil
import unicodedata
from datetime import date, datetime, time
from pathlib import Path

import pymupdf

from engine.base import UserError, note, open_pdf, progress, save, target

FIELD_TYPES = {pymupdf.PDF_WIDGET_TYPE_TEXT, pymupdf.PDF_WIDGET_TYPE_CHECKBOX, pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON,
               pymupdf.PDF_WIDGET_TYPE_COMBOBOX, pymupdf.PDF_WIDGET_TYPE_LISTBOX}
YES = {"si", "s", "x", "1", "true", "verdadero", "yes", "y", "on"}
RESERVED = re.compile(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?$")


def plain(text):
    """Compare names without accents, case or repeated spaces."""
    text = unicodedata.normalize("NFD", str(text)).casefold()
    return re.sub(r"[\s_]+", " ", "".join(c for c in text if not unicodedata.combining(c))).strip()


def safe_name(text, limit=120):
    """A file name that Windows accepts."""
    text = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "-", text)
    text = re.sub(r"\s+", " ", text).strip(" .-_")[:limit].strip(" .-_")
    return f"_{text}" if RESERVED.match(text) else text


# ---------- fill in bulk ----------

def as_text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Sí" if value else "No"
    if isinstance(value, datetime):
        return value.strftime("%d/%m/%Y" if value.time() == time() else "%d/%m/%Y %H:%M")
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    if isinstance(value, float):
        return f"{value:.10g}" if abs(value) < 1e10 else f"{value:.2f}"
    return str(value).strip()


def read_table(path):
    """Return (headers, rows) as text. Rows without any value are skipped."""
    if path.suffix.lower() == ".csv":
        data = path.read_bytes()
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", "replace")  # What Excel writes in Spanish.
        first = text.split("\n", 1)[0]
        table = list(csv.reader(io.StringIO(text), delimiter=max(";,\t", key=first.count)))
    else:
        import openpyxl
        try:
            book = openpyxl.load_workbook(path, read_only=True, data_only=True)
        except Exception as e:
            raise UserError("No se pudo abrir el Excel. Guárdalo como .xlsx sin contraseña.") from e
        table = [list(r) for r in book.worksheets[0].iter_rows(values_only=True)]
        book.close()
    table = [[as_text(v) for v in row] for row in table]
    table = [row for row in table if any(row)]
    if not table:
        raise UserError("La tabla está vacía.")
    headers = table[0]
    repeated = {h for h in headers if h and [plain(x) for x in headers].count(plain(h)) > 1}
    if repeated:
        raise UserError(f"Hay columnas repetidas en la tabla: {', '.join(sorted(repeated))}.")
    return headers, [row + [""] * (len(headers) - len(row)) for row in table[1:]]


def form_fields(doc):
    names = []
    for page in doc:
        for w in page.widgets():
            if w.field_type in FIELD_TYPES and w.field_name not in names:
                names.append(w.field_name)
    return names


def set_field(w, text):
    if w.field_type == pymupdf.PDF_WIDGET_TYPE_CHECKBOX:
        w.field_value = plain(text) in YES or plain(text) == plain(w.on_state() or "")
    elif w.field_type == pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON:
        if plain(text) != plain(w.on_state() or ""):
            return
        w.field_value = True
    elif w.field_type in (pymupdf.PDF_WIDGET_TYPE_COMBOBOX, pymupdf.PDF_WIDGET_TYPE_LISTBOX):
        # Options are plain texts or (stored value, visible text) pairs.
        pairs = [c if isinstance(c, (tuple, list)) else (c, c) for c in w.choice_values or []]
        w.field_value = next((a for a, b in pairs if plain(text) in (plain(a), plain(b))), text)
    else:
        w.field_value = text
    w.update()


def fill_batch(files, o, out):
    forms = [f for f in files if f[0].suffix.lower() == ".pdf"]
    tables = [f for f in files if f[0].suffix.lower() != ".pdf"]
    if len(forms) != 1 or len(tables) > 1:
        raise UserError("Añade un solo formulario PDF y una sola tabla (.xlsx o .csv).")
    path, name = forms[0]
    doc = open_pdf(path)
    fields = form_fields(doc)
    if not fields:
        raise UserError("El PDF no tiene campos que rellenar. Créalos antes con «Formularios».")
    if not tables:
        return [template(fields, target(out, name, "_datos", ".xlsx"), out)]
    headers, rows = read_table(tables[0][0])
    if not rows:
        raise UserError("La tabla solo tiene la fila de títulos.")
    by_name = {plain(f): f for f in fields}
    columns = {i: by_name[plain(h)] for i, h in enumerate(headers) if plain(h) in by_name}
    if not columns:
        raise UserError("Ninguna columna coincide con los campos del PDF, que se llaman: " + ", ".join(fields[:30]) + ".")
    pattern = (o.get("name") or "").strip() or Path(name).stem + " {n}"
    known = {plain(h): i for i, h in enumerate(headers) if h}
    unknown = [t for t in re.findall(r"\{([^{}]+)\}", pattern) if plain(t) not in known and plain(t) != "n"]
    if unknown:
        raise UserError(f"La tabla no tiene la columna «{unknown[0]}» que usas en el nombre.")
    doc.close()
    result, joined = [], pymupdf.open() if o.get("single") else None
    for n, row in enumerate(rows, 1):
        progress(f"Rellenando {n} de {len(rows)}")
        copy, values = pymupdf.open(path), {f: row[i] for i, f in columns.items()}
        for page in copy:
            for w in page.widgets():
                if w.field_name in values and w.field_type in FIELD_TYPES:
                    set_field(w, values[w.field_name])
        # Fields with the same name share their value, so a joined file needs fixed answers.
        if o.get("flatten") or joined is not None:
            copy.bake()
        if joined is not None:
            joined.insert_pdf(copy)
            copy.close()
            continue
        value = lambda m: str(n) if plain(m[1]) == "n" and "n" not in known else row[known[plain(m[1])]]
        title = safe_name(re.sub(r"\{([^{}]+)\}", value, pattern)) or f"{Path(name).stem} {n}"
        result.append(save(copy, target(out, title + ".pdf")))
    if joined is not None:
        result = [save(joined, target(out, name, "_relleno"))]
    lines = [f"{len(rows)} fila(s) rellenadas."]
    spare = [h for i, h in enumerate(headers) if h and i not in columns]
    empty = [f for f in fields if f not in columns.values()]
    if spare:
        lines.append(f"Columnas sin campo en el PDF: {', '.join(spare)}.")
    if empty:
        lines.append(f"Campos sin columna, que quedaron como estaban: {', '.join(empty)}.")
    note(out, "\n".join(lines))
    return result


def template(fields, dest, out):
    import openpyxl
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Datos"
    for i, field in enumerate(fields, 1):
        cell = sheet.cell(1, i, field)
        cell.data_type, cell.font = "s", Font(bold=True)  # A name starting with "=" is not a formula.
        sheet.column_dimensions[get_column_letter(i)].width = max(14, min(40, len(field) + 4))
    sheet.freeze_panes = "A2"
    book.save(dest)
    note(out, f"Plantilla con los {len(fields)} campos del formulario. Escribe una fila por documento y vuelve aquí con el "
              "PDF y esta tabla.")
    return dest


# ---------- rename ----------

MONTHS = {m: i % 12 + 1 for i, m in enumerate(
    "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre "
    "january february march april may june july august september october november december".split())}
MONTHS["setiembre"] = 9
NAMES = "|".join(MONTHS)
DATES = re.compile(
    r"(?<!\d)(?P<y1>(?:19|20)\d\d)[-/.](?P<m1>\d{1,2})[-/.](?P<d1>\d{1,2})(?!\d)"
    r"|(?<!\d)(?P<d2>\d{1,2})[-/.](?P<m2>\d{1,2})[-/.](?P<y2>(?:19|20)\d\d)(?!\d)"
    rf"|(?<!\d)(?P<d3>\d{{1,2}})(?:\s+de)?\s+(?P<m3>{NAMES})(?:\s+del?|,)?\s+(?P<y3>(?:19|20)\d\d)"
    rf"|(?P<m4>{NAMES})\s+(?P<d4>\d{{1,2}}),?\s+(?P<y4>(?:19|20)\d\d)", re.I)
# The code must hold a digit; otherwise "Factura emitida" would give "emitida".
FOLIO = re.compile(r"(?i)\b(?:folio(?!\s+fiscal)|factura|invoice|recibo|pedido|expediente|contrato)\b"
                   r"(?:\s*(?:n[úu]m(?:ero)?|no|n[.º°]|number|#)?\s*[.:º°#]*\s*)(?-i:([A-Z]{0,6}[-/ ]?\d[\w/-]*))")
RFC = re.compile(r"(?<!\w)[A-ZÑ&]{3,4}\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])[A-Z\d]{3}(?!\w)")
TOTAL = re.compile(r"(?im)^\s*(?:importe\s+)?total(?:\s+(?:a pagar|due|general))?\s*[:=]?\s*(?:mxn|usd|eur|[$€])?\s*"
                   r"(\d[\d.,]*\d|\d)")
TOKENS = ("fecha", "folio", "rfc", "total", "titulo", "dato", "original", "n")


def find_date(text):
    for m in DATES.finditer(text):
        for k in "1234":
            if m[f"y{k}"]:
                month = m[f"m{k}"]
                try:
                    return date(int(m[f"y{k}"]), MONTHS.get(month.lower()) or int(month), int(m[f"d{k}"])).isoformat()
                except ValueError:
                    break  # 45/13/2026 is not a date: keep looking.
    return ""


def find_after(text, label):
    """What follows a label, on the same line or on the next one."""
    if not label:
        return ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for i, line in enumerate(lines):
        at = line.casefold().find(label.casefold())
        if at >= 0:
            rest = line[at + len(label):].strip(" :.-\t")
            return rest or (lines[i + 1] if i + 1 < len(lines) else "")
    return ""


def heading(page):
    """The biggest text at the top half of the first page."""
    best, size = "", 0
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            text = "".join(s["text"] for s in line["spans"]).strip()
            big = max((s["size"] for s in line["spans"]), default=0)
            if len(re.findall(r"[^\W\d_]", text)) > 2 and big > size + .5 and line["bbox"][1] < page.rect.height / 2:
                best, size = text, big
    return best[:70]


def rename(files, o, out):
    pattern = (o.get("template") or "").strip()
    used = [plain(t) for t in re.findall(r"\{([^{}]*)\}", pattern)]
    wrong = [t for t in used if t not in TOKENS]
    if not used or wrong:
        raise UserError((f"No conozco el dato «{wrong[0]}». " if wrong else "Usa al menos un dato en el nombre. ")
                        + "Puedes usar: " + ", ".join(f"{{{t}}}" for t in TOKENS) + ".")
    label = (o.get("label") or "").strip()
    if "dato" in used and not label:
        raise UserError("Para usar {dato}, escribe el texto que lo precede, por ejemplo «Cliente:».")
    result, lines = [], []
    for n, (path, name) in enumerate(files, 1):
        progress(f"Leyendo {name}")
        with open_pdf(path) as doc:
            text = "\n".join(doc[i].get_text(sort=True) for i in range(min(3, doc.page_count)))
            first = lambda rule: (m := rule.search(text)) and m[m.re.groups] or ""
            find = {"fecha": lambda: find_date(text), "folio": lambda: first(FOLIO), "rfc": lambda: first(RFC),
                    "total": lambda: first(TOTAL), "titulo": lambda: heading(doc[0]),
                    "dato": lambda: re.split(r"\s{3,}", find_after(text, label))[0][:70],
                    "original": lambda: Path(name).stem, "n": lambda: str(n)}
            values = {t: safe_name(find[t]()) for t in set(used)}
        facts = [t for t in used if t not in ("original", "n")]
        missing = [t for t in facts if not values[t]]
        if facts and len(missing) == len(facts):
            title, remark = Path(name).stem, "  (sin cambios: no se encontró ningún dato)"
        else:
            title = re.sub(r"\{([^{}]*)\}", lambda m: values[plain(m[1])], pattern)
            title = re.sub(r"([ _-])(?:\s*[_-])+", r"\1", re.sub(r"[(\[]\s*[)\]]", "", title))  # Gaps left by missing data.
            title = safe_name(title) or Path(name).stem
            remark = f"  (falta: {', '.join(missing)})" if missing else ""
        dest = target(out, title + ".pdf")
        shutil.copyfile(path, dest)  # Same bytes: signatures stay valid.
        result.append(dest)
        lines.append(f"{name} → {dest.name}{remark}")
    note(out, "\n".join(lines))
    return result
