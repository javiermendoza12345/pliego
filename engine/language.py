"""Summaries and translation."""
import contextlib
import math
import re
import shutil
import tempfile
import unicodedata
import zipfile
from collections import Counter
from pathlib import Path

import pymupdf

from engine.base import DATA, note, open_pdf, progress, save, target, UserError
from engine.editing import put_text

STOP = set("""de la que el en y a los del se las por un para con no una su al lo como más pero sus le ya o este sí porque
esta entre cuando muy sin sobre también me hasta hay donde quien desde todo nos durante todos uno les ni contra otros ese
eso ante ellos e esto mí antes algunos qué unos yo otro otras otra él tanto esa estos mucho the of and to in is that it for
as was with be by on not he his but at are this have from or had an they which one you were her all their there been if
more when will would who so no what up its about than into them can only other could these may our we such""".split())


def summarize(files, o, out):
    """Quick mode picks the most representative sentences; the other one writes with a local model."""
    result, amount = [], int(o.get("length", 7))
    if o.get("mode") == "ai":
        import local_ai
        with local_ai.Model() as model:
            for path, name in files:
                text = "\n\n".join(b[4].replace("\n", " ").strip() for p in open_pdf(path)
                                   for b in p.get_text("blocks") if b[6] == 0)
                if len(text.split()) < 30:
                    raise UserError("No hay texto suficiente para resumir. Si es un escaneo, pásalo por OCR.")
                body = (f"# Resumen de {Path(name).stem}\n\n{local_ai.summarize(model, text, amount)}\n\n"
                        "Resumen escrito por una IA local: puede contener errores, compruébalo con el original.")
                dest = target(out, name, "_resumen", ".md")
                dest.write_text(body, encoding="utf-8")
                note(out, body + "\n\n")
                result.append(dest)
        return result
    for path, name in files:
        text = "\n".join(b[4].replace("\n", " ") for p in open_pdf(path) for b in p.get_text("blocks") if b[6] == 0)
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if len(s.split()) > 5]
        if not sentences:
            raise UserError("No hay texto suficiente para resumir. Si es un escaneo, pásalo por OCR.")
        tokens = [[w for w in re.findall(r"[^\W\d_]{3,}", s.lower()) if w not in STOP] for s in sentences]
        freq = Counter(w for t in tokens for w in set(t))
        scores = {i: sum(freq[w] for w in set(t)) / (len(set(t)) + 6) for i, t in enumerate(tokens)}
        chosen, seen = [], []
        for i in sorted(scores, key=scores.get, reverse=True):
            bag = set(tokens[i])
            if bag and all(len(bag & s) / len(bag | s) < 0.5 for s in seen):
                chosen.append(i)
                seen.append(bag)
            if len(chosen) == amount:
                break
        keys = ", ".join(w for w, _ in Counter(w for t in tokens for w in t).most_common(8))
        body = f"# Resumen de {Path(name).stem}\n\n**Temas:** {keys}\n\n" + "\n".join(f"- {sentences[i]}" for i in sorted(chosen))
        dest = target(out, name, "_resumen", ".md")
        dest.write_text(body, encoding="utf-8")
        result.append(dest)
        note(out, body + "\n\n")
    return result


PASSAGE, PASSAGES = 110, 7  # Words per passage and how many the model reads: long prompts are slow on a CPU.


def passages(doc):
    """Split the text into [(page number, passage)] of similar length."""
    result = []
    for page in doc:
        words = []
        for block in page.get_text("blocks", sort=True):
            if block[6] == 0:
                words += block[4].split()
                while len(words) > PASSAGE * 1.5:
                    result.append((page.number + 1, " ".join(words[:PASSAGE])))
                    words = words[PASSAGE - 15:]  # A small overlap keeps sentences whole.
        if words:
            result.append((page.number + 1, " ".join(words)))
    return result


def stems(text):
    """Word beginnings, so «firmaron» also finds «firma»."""
    text = unicodedata.normalize("NFD", text.lower())
    words = re.findall(r"[^\W_]+", "".join(c for c in text if not unicodedata.combining(c)))
    return [w[:5] for w in words if (len(w) > 2 or w.isdigit()) and w not in PLAIN_STOP]


PLAIN_STOP = {"".join(c for c in unicodedata.normalize("NFD", w) if not unicodedata.combining(c)) for w in STOP}


def relevant(parts, question):
    """The passages that share the rarest words with the question (BM25), in reading order."""
    if len(parts) <= PASSAGES:
        return parts
    bags = [Counter(stems(t)) for _, t in parts]
    average = sum(sum(b.values()) for b in bags) / len(bags) or 1
    scores = []
    for i, bag in enumerate(bags):
        score, size = 0, sum(bag.values())
        for word in set(stems(question)):
            seen = sum(word in b for b in bags)
            weight = math.log(1 + (len(bags) - seen + .5) / (seen + .5))
            score += weight * bag[word] * 2.5 / (bag[word] + 1.5 * (.25 + .75 * size / average))
        scores.append((score, -i))
    best = [-i for score, i in sorted(scores, reverse=True)[:PASSAGES] if score > 0]
    return [parts[i] for i in sorted(best)] if best else []


def ask(files, o, out):
    import local_ai
    question = " ".join((o.get("question") or "").split())
    if len(question) < 4:
        raise UserError("Escribe tu pregunta.")
    if len(question) > 500:
        raise UserError("La pregunta es demasiado larga: 500 caracteres como máximo.")
    result, texts = [], []
    for path, name in files:
        with open_pdf(path) as doc:
            texts.append(passages(doc))
        if not texts[-1]:
            raise UserError(f"«{name}» no tiene texto. Si es un escaneo, pásalo antes por OCR.")
    chosen = [relevant(parts, question) for parts in texts]
    with local_ai.Model() if any(chosen) else contextlib.nullcontext() as model:
        for (path, name), parts in zip(files, chosen):
            progress(f"Buscando la respuesta en {name}")
            body = f"# {name}\n\n**{question}**\n\n" + (
                local_ai.answer(model, parts, question) if parts else
                "Ninguna palabra de la pregunta aparece en el documento. Prueba a decirlo de otra manera, en el idioma del PDF.")
            dest = target(out, name, "_respuesta", ".md")
            dest.write_text(body, encoding="utf-8")
            note(out, body.replace("**", "") + "\n\n")
            result.append(dest)
    return result


INDEX_URL = "https://raw.githubusercontent.com/argosopentech/argospm-index/main/index.json"
_models = {}


def language_model(src, dst):
    """Load an offline Argos model, downloading it the first time it is used."""
    key = f"{src}_{dst}"
    if key in _models:
        return _models[key]
    folder = DATA / "models" / key
    if not folder.exists():
        import httpx
        try:
            entry = next((e for e in httpx.get(INDEX_URL, timeout=30).raise_for_status().json()
                          if e.get("from_code") == src and e.get("to_code") == dst), None)
            if not entry:
                return None
            with tempfile.TemporaryDirectory() as tmp:
                pack = Path(tmp) / "model.zip"
                with httpx.stream("GET", entry["links"][0], timeout=60, follow_redirects=True) as r, open(pack, "wb") as f:
                    r.raise_for_status()
                    for chunk in r.iter_bytes():
                        f.write(chunk)
                with zipfile.ZipFile(pack) as z:
                    z.extractall(Path(tmp) / "x")
                root = next((Path(tmp) / "x").rglob("sentencepiece.model")).parent
                folder.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(root, folder)
        except (httpx.HTTPError, StopIteration, zipfile.BadZipFile) as e:
            raise UserError("No se pudo descargar el modelo de idioma. Revisa tu conexión.") from e
    import ctranslate2
    import sentencepiece
    _models[key] = (ctranslate2.Translator(str(folder / "model"), device="cpu"),
                    sentencepiece.SentencePieceProcessor(str(folder / "sentencepiece.model")))
    return _models[key]


def translate_texts(texts, src, dst):
    model = language_model(src, dst)
    if model is None:
        if "en" in (src, dst):
            raise UserError("Esa combinación de idiomas no está disponible.")
        return translate_texts(translate_texts(texts, src, "en"), "en", dst)
    engine, sp = model
    parts, owner = [], []
    for i, t in enumerate(texts):
        for s in re.split(r"(?<=[.!?;:])\s+", t.strip()):
            if s:
                parts.append(sp.encode(s, out_type=str))
                owner.append(i)
    result = [[] for _ in texts]
    for i, r in zip(owner, engine.translate_batch(parts, max_batch_size=16, beam_size=2, replace_unknowns=True)):
        result[i].append("".join(r.hypotheses[0]).replace("\u2581", " ").strip())
    return [" ".join(r) for r in result]


def translate(files, o, out):
    src, dst = o.get("from", "en"), o.get("to", "es")
    if src == dst:
        raise UserError("Elige dos idiomas distintos.")
    if o.get("engine") == "ai":
        import local_ai
        with local_ai.Model() as model:
            return translate_files(files, out, dst, lambda texts: local_ai.translate(model, texts, src, dst))
    return translate_files(files, out, dst, lambda texts: translate_texts(texts, src, dst))


def translate_files(files, out, dst, work):
    result, skipped = [], 0
    for path, name in files:
        doc, any_text = open_pdf(path), False
        for page in doc:
            progress(f"Traduciendo página {page.number + 1} de {doc.page_count}")
            if page.rotation:
                page.remove_rotation()
            blocks = []
            for b in page.get_text("dict")["blocks"]:
                spans = [s for ln in b.get("lines", []) for s in ln["spans"] if s["text"].strip()]
                text = " ".join("".join(s["text"] for s in ln["spans"]).strip() for ln in b.get("lines", []))
                if spans and re.search(r"[^\W\d_]", text):
                    blocks.append((pymupdf.Rect(b["bbox"]), text, max(spans, key=lambda s: len(s["text"]))))
            if not blocks:
                continue
            any_text = True
            done = work([b[1] for b in blocks])
            skipped += sum(t is None for t in done)
            blocks, done = [b for b, t in zip(blocks, done) if t], [t for t in done if t]
            if not blocks:
                continue
            for rect, _, _ in blocks:
                page.add_redact_annot(rect, fill=False, cross_out=False)
            page.apply_redactions(images=0, graphics=0)
            for (rect, _, s), text in zip(blocks, done):
                put_text(page, rect + (0, 0, 6, 4), {"text": text, "size": s["size"], "bold": s["flags"] & 16,
                                                     "color": f"#{s['color'] & 0xFFFFFF:06x}"})
        if not any_text:
            raise UserError("El PDF no tiene texto. Pásalo antes por OCR.")
        doc.subset_fonts()
        result.append(save(doc, target(out, name, f"_{dst}")))
    if skipped:
        note(out, f"{skipped} fragmento(s) quedaron en el idioma original porque la traducción no era fiable.")
    return result
