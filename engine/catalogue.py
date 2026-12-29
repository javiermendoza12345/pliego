"""The list of tools. The interface is generated from it."""
import tempfile
from pathlib import Path

from engine.base import _status, IMAGE_EXT, progress
from engine.bulk import fill_batch, rename
from engine.comparing import compare
from engine.editing import crop, edit, forms, page_numbers, watermark
from engine.from_pdf import check_pdfa, pdf_to_excel, pdf_to_image, pdf_to_pdfa, pdf_to_ppt, pdf_to_text, pdf_to_word
from engine.language import ask, summarize, translate
from engine.optimise import compress, ocr, repair
from engine.organise import bookmarks, extract_pages, merge, organize, remove_pages, rotate, split
from engine.security import clean_hidden, protect, redact, unlock
from engine.signing import sign, verify_signatures
from engine.to_pdf import excel_to_pdf, html_to_pdf, image_to_pdf, ppt_to_pdf, scan_to_pdf, word_to_pdf


def f(key, label, kind="text", default="", options=None, when=None, hint=None):
    return {"key": key, "label": label, "type": kind, "default": default, "options": options, "when": when, "hint": hint}


PAGES = f("pages", "Páginas", hint="Vacío = todas. Ejemplo: 1-3,5,8-")
NINE = [[f"{v}-{h}", f"{a} {b}"] for v, a in (("top", "Arriba"), ("middle", "Centro"), ("bottom", "Abajo"))
        for h, b in (("left", "izquierda"), ("center", "centro"), ("right", "derecha"))]
LANGS = [["es", "Español"], ["en", "Inglés"], ["fr", "Francés"], ["de", "Alemán"], ["it", "Italiano"], ["pt", "Portugués"]]
PDF, IMG = [".pdf"], sorted(IMAGE_EXT)
AI_HINT = "La IA local tarda más y la primera vez descarga el modelo (1,5 GB). Nada sale de este equipo."
TOOLS, OPS = [], {}


def tool(op, group, name, text, fields=(), accept=PDF, view=None, minimum=1):
    OPS[op.__name__] = op
    TOOLS.append({"id": op.__name__, "group": group, "name": name, "text": text, "fields": list(fields),
                  "accept": accept, "view": view, "min": minimum})


A, B, C, D, E, G = "Ordenar", "Mejorar", "Llevar a PDF", "Sacar de PDF", "Editar", "Proteger"
tool(merge, A, "Unir", "Junta varios PDF en uno, en el orden que elijas.",
     [f("bookmarks", "Crear un marcador por archivo", "checkbox", True)], minimum=2)
tool(split, A, "Dividir", "Separa un PDF en varios archivos.", [
    f("mode", "Dividir por", "select", "ranges", [["ranges", "Rangos"], ["every", "Cada cierto número de páginas"],
                                                   ["size", "Tamaño máximo"], ["bookmarks", "Marcadores"]]),
    f("ranges", "Rangos", default="1", when=["mode", "ranges"], hint="Cada rango es un archivo: 1-3,4-6"),
    f("every", "Páginas por archivo", "number", 1, when=["mode", "every"]),
    f("size", "Máximo por archivo (MB)", "number", 5, when=["mode", "size"])])
tool(organize, A, "Organizar páginas", "Mueve, gira, duplica o elimina páginas viéndolas.", view="organize")
tool(extract_pages, A, "Extraer páginas", "Crea un PDF solo con las páginas que indiques.", [f("pages", "Páginas", hint="Ejemplo: 1-3,5")])
tool(remove_pages, A, "Quitar páginas", "Elimina las páginas que no necesitas.", [f("pages", "Páginas a quitar", hint="Ejemplo: 2,4-6")])
tool(rotate, A, "Girar", "Gira todas las páginas o solo algunas.", [
    f("angle", "Giro", "select", "90", [["90", "90° a la derecha"], ["180", "180°"], ["270", "90° a la izquierda"]]), PAGES])
tool(bookmarks, A, "Editar marcadores", "Crea o corrige el índice del PDF.", view="bookmarks")
tool(compress, B, "Comprimir", "Reduce el peso conservando la mejor calidad posible.", [
    f("level", "Compresión", "select", "medium", [["low", "Ligera, máxima calidad"], ["medium", "Equilibrada"], ["high", "Fuerte, menor peso"],
                                                       ["target", "Hasta un tamaño"]]),
    f("target", "Tamaño máximo (MB)", "number", 5, when=["level", "target"], hint="Se conserva la mejor calidad que quepa."),
    f("gray", "Pasar a escala de grises", "checkbox", False)])
tool(repair, B, "Reparar", "Intenta recuperar un PDF dañado.")
tool(ocr, B, "Reconocer texto (OCR)", "Convierte escaneos en PDF donde puedes buscar y copiar.", [
    f("txt", "Guardar también el texto en .txt", "checkbox", False),
    f("force", "Procesar también páginas que ya tienen texto", "checkbox", False)])
tool(word_to_pdf, C, "Word a PDF", "Convierte documentos .docx.", accept=[".docx", ".doc", ".odt", ".rtf"])
tool(excel_to_pdf, C, "Excel a PDF", "Convierte hojas de cálculo .xlsx.",
     [f("fit", "Ajustar al ancho de la página", "checkbox", True)], accept=[".xlsx", ".xls", ".ods"])
tool(ppt_to_pdf, C, "PowerPoint a PDF", "Convierte presentaciones .pptx.", accept=[".pptx", ".ppt", ".odp"])
tool(image_to_pdf, C, "Imágenes a PDF", "Reúne fotos e imágenes en un PDF.", [
    f("size", "Tamaño de página", "select", "a4", [["a4", "A4"], ["letter", "Carta"], ["fit", "Igual que la imagen"]]),
    f("margin", "Margen", "select", "0", [["0", "Sin margen"], ["18", "Pequeño"], ["40", "Grande"]]),
    f("separate", "Un PDF por imagen", "checkbox", False)], accept=IMG)
tool(scan_to_pdf, C, "Escanear a PDF", "Usa la cámara o fotos: endereza la hoja y limpia la imagen.", [
    f("look", "Aspecto", "select", "color", [["color", "Color"], ["gray", "Grises"], ["bw", "Blanco y negro nítido"]]),
    f("crop", "Detectar y enderezar la hoja", "checkbox", True),
    f("ocr", "Reconocer el texto", "checkbox", True)], accept=IMG, view="camera")
tool(html_to_pdf, C, "Web a PDF", "Convierte una dirección web o un archivo HTML.",
     [f("url", "Dirección web", hint="https://…")], accept=[".html", ".htm"], minimum=0)
tool(pdf_to_word, D, "PDF a Word", "Obtén un .docx editable.")
tool(pdf_to_excel, D, "PDF a Excel", "Lleva las tablas a una hoja de cálculo.",
     [f("tables_only", "Solo tablas, ignorar el resto", "checkbox", False)])
tool(pdf_to_ppt, D, "PDF a PowerPoint", "Convierte cada página en una diapositiva.",
     [f("editable", "Texto editable", "checkbox", True)])
tool(pdf_to_image, D, "PDF a imagen", "Exporta páginas o extrae las imágenes incrustadas.", [
    f("mode", "Qué obtener", "select", "pages", [["pages", "Una imagen por página"], ["extract", "Imágenes incrustadas"]]),
    f("format", "Formato", "select", "jpg", [["jpg", "JPG"], ["png", "PNG"]], ["mode", "pages"]),
    f("dpi", "Resolución", "select", "150", [["96", "Pantalla, 96 ppp"], ["150", "Normal, 150 ppp"], ["300", "Impresión, 300 ppp"]], ["mode", "pages"]),
    f("pages", "Páginas", when=["mode", "pages"], hint="Vacío = todas")])
tool(pdf_to_text, D, "PDF a texto", "Extrae el contenido como texto o Markdown.",
     [f("format", "Formato", "select", "txt", [["txt", "Texto"], ["md", "Markdown"]])])
tool(pdf_to_pdfa, D, "PDF a PDF/A", "Prepara el documento para archivo a largo plazo (PDF/A-2b).",
     [f("check", "Comprobar el resultado con veraPDF", "checkbox", False)])
tool(check_pdfa, D, "Comprobar PDF/A", "Verifica con veraPDF si un documento cumple la norma. Necesita Java; "
     "la primera vez descarga veraPDF (12 MB).")
tool(edit, E, "Editar PDF", "Cambia textos, añade notas, dibujos, formas e imágenes.", view="edit")
tool(forms, E, "Formularios", "Rellena campos o crea los tuyos.",
     [f("flatten", "Fijar respuestas para que no se editen", "checkbox", False)], view="forms")
tool(fill_batch, E, "Rellenar en lote", "Un formulario y una tabla: sale un PDF por cada fila. Añade solo el formulario para obtener la "
     "tabla en blanco.", [
         f("name", "Nombre de cada PDF", hint="Usa los títulos de tus columnas: Constancia {Nombre}. Vacío = numerados."),
         f("flatten", "Fijar respuestas para que no se editen", "checkbox", False),
         f("single", "Juntar todo en un solo PDF", "checkbox", False)], accept=[".pdf", ".xlsx", ".csv"])
tool(rename, A, "Renombrar por contenido", "Pone nombre a cada PDF con los datos que encuentra dentro.", [
    f("template", "Nombre", default="{fecha} {titulo}",
      hint="Datos disponibles: {fecha}, {folio}, {rfc}, {total}, {titulo}, {dato}, {original} y {n}."),
    f("label", "Texto que precede a {dato}", hint="Por ejemplo, «Cliente:» toma lo que viene después.")])
tool(watermark, E, "Marca de agua", "Estampa un texto o un logotipo.", [
    f("kind", "Tipo", "select", "text", [["text", "Texto"], ["image", "Imagen"]]),
    f("text", "Texto", default="BORRADOR", when=["kind", "text"]), f("image", "Imagen", "file", when=["kind", "image"], hint=",".join(IMG)),
    f("size", "Tamaño", "number", 48), f("color", "Color", "color", "#1f6f78", when=["kind", "text"]),
    f("opacity", "Opacidad (%)", "number", 30), f("angle", "Ángulo", "number", 45),
    f("position", "Posición", "select", "middle-center", NINE + [["mosaic", "Mosaico"]]),
    f("layer", "Capa", "select", "over", [["over", "Sobre el contenido"], ["under", "Detrás del contenido"]]), PAGES])
tool(page_numbers, E, "Numerar páginas", "Añade numeración con tu formato.", [
    f("template", "Formato", default="{n}", hint="Ejemplo: Página {n} de {total}"),
    f("position", "Posición", "select", "bottom-center", [n for n in NINE if not n[0].startswith("middle")]),
    f("start", "Empezar en", "number", 1), f("size", "Tamaño", "number", 11), f("color", "Color", "color", "#222222"), PAGES])
tool(crop, E, "Recortar", "Dibuja el área visible que quieres conservar.",
     [f("all", "Aplicar a todas las páginas", "checkbox", True)], view="crop")
tool(translate, E, "Traducir", "Traduce el texto conservando el diseño, sin enviar el documento a nadie.", [
    f("from", "Del", "select", "en", LANGS), f("to", "Al", "select", "es", LANGS,
      hint="La primera vez descarga el modelo de idioma (unos 100 MB). Después funciona sin conexión."),
    f("engine", "Método", "select", "fast", [["fast", "Rápido"], ["ai", "IA local"]], hint=AI_HINT)])
tool(summarize, E, "Resumir", "Extrae las frases más importantes o escribe un resumen con IA local.",
     [f("mode", "Método", "select", "quick", [["quick", "Rápido: frases del original"], ["ai", "IA local: texto redactado"]],
        hint=AI_HINT), f("length", "Extensión", "select", "7", [["4", "Breve"], ["7", "Media"], ["14", "Detallada"]])])
tool(ask, E, "Preguntar al documento", "La IA local responde con lo que dice el PDF y te muestra de qué página lo saca.",
     [f("question", "Tu pregunta", hint=AI_HINT + " Comprueba la respuesta en la página citada.")])
tool(sign, G, "Firmar", "Dibuja, escribe o sube tu firma, con certificado digital opcional.", [
    f("cert", "Certificado digital", "select", "none", [["none", "Sin certificado"], ["self", "Crear uno propio"], ["p12", "Usar mi .p12 / .pfx"]]),
    f("signer", "Nombre del firmante", when=["cert", "self"], hint="Detecta cambios, pero otros lectores no reconocerán la identidad."),
    f("p12", "Certificado", "file", when=["cert", "p12"], hint=".p12,.pfx"),
    f("password", "Contraseña del certificado", "password", when=["cert", "p12"]),
    f("stamp", "Sello de tiempo", "select", "none", [["none", "Sin sello"], ["digicert", "DigiCert"], ["freetsa", "FreeTSA"]],
      when=["cert", ["self", "p12"]], hint="Un tercero acredita la fecha. Necesita internet y solo recibe una huella, no el documento."),
    f("reason", "Motivo (opcional)", when=["cert", ["self", "p12"]])], view="sign")
tool(verify_signatures, G, "Verificar firmas", "Comprueba quién firmó un PDF y si cambió después.")
tool(protect, G, "Poner contraseña", "Cifra el PDF con AES de 256 bits.", [
    f("password", "Contraseña", "password"), f("print", "Permitir imprimir", "checkbox", True),
    f("copy", "Permitir copiar texto", "checkbox", False), f("modify", "Permitir modificar", "checkbox", False)])
tool(unlock, G, "Desbloquear", "Quita la contraseña que conoces y las restricciones.",
     [f("password", "Contraseña actual", "password", hint="Déjala vacía si el PDF se abre sin contraseña.")])
tool(redact, G, "Censurar", "Elimina de verdad información sensible, no solo la tapa.", [
    f("terms", "Palabras o frases", hint="Separadas por comas"), f("email", "Correos electrónicos", "checkbox", False),
    f("phone", "Teléfonos", "checkbox", False), f("card", "Números de tarjeta", "checkbox", False),
    f("curp", "CURP", "checkbox", False), f("rfc", "RFC", "checkbox", False), f("clabe", "CLABE", "checkbox", False),
    f("iban", "IBAN", "checkbox", False)], view="redact")
tool(clean_hidden, G, "Quitar datos ocultos", "Elimina autor, fechas, comentarios y adjuntos antes de compartir.", [
    f("metadata", "Autor, fechas y datos de las fotos", "checkbox", True), f("comments", "Comentarios y notas", "checkbox", True),
    f("attachments", "Archivos adjuntos", "checkbox", True), f("scripts", "Programas incrustados", "checkbox", True)])
tool(compare, G, "Comparar", "Resalta las diferencias entre dos versiones.", [
    f("mode", "Qué comparar", "select", "text", [["text", "Texto"], ["visual", "Aspecto: imágenes y diseño"], ["both", "Las dos cosas"]])],
     minimum=2)


def run(steps, files, out):
    """Run one or more steps in sequence. Returns (paths, note)."""
    out = Path(out)
    files = [(Path(p), n) for p, n in files]
    # Temporary files live inside the job folder, so they are removed even if the job is cancelled.
    (out / "tmp").mkdir(parents=True)
    tempfile.tempdir = str(out / "tmp")
    try:
        for i, (op, opts) in enumerate(steps):
            _status.update(file=out / "_progress.txt", prefix=f"Paso {i + 1} de {len(steps)}. " if len(steps) > 1 else "")
            progress("")
            folder = out / str(i)
            folder.mkdir()
            files = [(p, p.name) for p in OPS[op](files, opts, folder)]
    finally:
        tempfile.tempdir = None
    remark = folder / "_note.txt"
    return [str(p) for p, _ in files], remark.read_text(encoding="utf-8").strip() if remark.exists() else ""
