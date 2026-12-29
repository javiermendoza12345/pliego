"""Visible and digital signatures."""
import io
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pymupdf

from engine.base import note, open_pdf, progress, save, target, UserError
from engine.editing import apply_items


STAMPS = {"digicert": "http://timestamp.digicert.com", "freetsa": "https://freetsa.org/tsr"}
MONTHS = "ene feb mar abr may jun jul ago sep oct nov dic".split()


def signed_before(doc):
    return any(w.field_type == pymupdf.PDF_WIDGET_TYPE_SIGNATURE and w.is_signed for p in doc for w in p.widgets()) \
        or doc.get_sigflags() == 3


def timestamper(kind):
    """Only the fingerprint of the signature travels to the service, never the document."""
    if kind in (None, "", "none"):
        return None
    if kind not in STAMPS:
        raise UserError("Ese servicio de sello de tiempo no existe.")
    from pyhanko.sign.timestamps import HTTPTimeStamper
    return HTTPTimeStamper(STAMPS[kind], timeout=20)


def sign(files, o, out):
    items, cert = o.get("items") or [], o.get("cert", "none")
    if not items and cert == "none":
        raise UserError("Coloca tu firma en la página o elige un certificado digital.")
    path, name = files[0]
    doc = open_pdf(path)
    earlier = signed_before(doc)
    if items and earlier:
        note(out, "Este PDF ya tenía firmas digitales. Al dibujar sobre la página dejan de ser válidas; para conservarlas, "
                  "firma solo con certificado, sin añadir nada a la página.")
    apply_items(doc, items)
    dest = target(out, name, "_firmado")
    if cert == "none":
        return [save(doc, dest)]
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import signers
    from pyhanko.sign.timestamps import TimestampRequestError
    if cert == "p12":
        if not o.get("p12"):
            raise UserError("Elige tu archivo de certificado (.p12 o .pfx).")
        blob, secret = Path(o["p12"]).read_bytes(), (o.get("password") or "").encode()
    else:
        blob, secret = self_signed((o.get("signer") or "").strip()), None
    try:
        signer = signers.SimpleSigner.load_pkcs12_data(blob, other_certs=[], passphrase=secret)
    except Exception:
        signer = None
    if signer is None:
        raise UserError("No se pudo abrir el certificado. Revisa el archivo y su contraseña.")
    # Rewriting the file would break earlier signatures, so then the original bytes are extended.
    data = path.read_bytes() if earlier and not items else doc.tobytes(garbage=3, deflate=True)
    writer = IncrementalPdfFileWriter(io.BytesIO(data), strict=False)
    meta = signers.PdfSignatureMetadata(field_name=f"Pliego_{int(datetime.now().timestamp() * 1000)}",
                                        reason=o.get("reason") or None, md_algorithm="sha256")
    stamp = timestamper(o.get("stamp"))
    if stamp:
        progress("Pidiendo el sello de tiempo")
    try:
        with open(dest, "wb") as f:
            signers.sign_pdf(writer, meta, signer=signer, timestamper=stamp, output=f)
    except (TimestampRequestError, OSError, TimeoutError) as e:
        if not stamp:
            raise
        raise UserError("El servicio de sello de tiempo no respondió. Prueba con el otro servicio o firma sin sello.") from e
    return [dest]


def windows_certificates():
    """(trusted roots, intermediates) known by Windows."""
    import ssl

    from asn1crypto import x509
    found = []
    for store in ("ROOT", "CA"):
        certs = []
        for data, kind, _ in ssl.enum_certificates(store) if hasattr(ssl, "enum_certificates") else []:
            if kind == "x509_asn":
                try:
                    cert = x509.Certificate.load(data)
                    cert.subject.native, cert.issuer.native, cert.key_identifier  # Lazy parser: find damage now.
                    certs.append(cert)
                except (ValueError, TypeError):
                    pass
        found.append(certs)
    return found


def when(moment):
    moment = moment.astimezone()
    return f"{moment.day} {MONTHS[moment.month - 1]} {moment.year}, {moment:%H:%M}"


def person(name):
    parts = name.native
    return str(parts.get("common_name") or parts.get("organization_name") or name.human_friendly)


def check_signature(sig, roots, others):
    """Describe one signature as (verdict, [details])."""
    from pyhanko.sign.diff_analysis import ModificationLevel
    from pyhanko.sign.validation import validate_pdf_signature
    from pyhanko.sign.validation.settings import KeyUsageConstraints
    from pyhanko.sign.validation.status import SignatureCoverageLevel
    from pyhanko_certvalidator import ValidationContext
    context = lambda: ValidationContext(trust_roots=roots, other_certs=others, allow_fetching=False)
    # Many ordinary certificates lack the "non repudiation" usage that the library asks for by default.
    status = validate_pdf_signature(sig, context(), context(), key_usage_settings=KeyUsageConstraints(key_usage=set()))
    cert, stamp, details = status.signing_cert, status.timestamp_validity, []
    sound = status.intact and status.valid
    level, whole = status.modification_level, status.coverage >= SignatureCoverageLevel.ENTIRE_REVISION
    if not sound:
        verdict = "NO VÁLIDA: el contenido firmado fue alterado o la firma está dañada."
    elif not whole:
        verdict = "DUDOSA: la firma no cubre todo el documento."
    elif level is None or level == ModificationLevel.OTHER or status.docmdp_ok is False:
        verdict = "MODIFICADO: la firma es auténtica, pero el documento cambió después de firmarse."
    elif level in (ModificationLevel.FORM_FILLING, ModificationLevel.ANNOTATIONS):
        verdict = "ÍNTEGRA: después solo se añadieron firmas, comentarios o respuestas de formulario."
    else:
        verdict = "ÍNTEGRA: el documento no ha cambiado desde que se firmó."
    self_made = cert.self_signed in ("yes", "maybe")
    if status.trusted:
        trust = f"reconocida, emitida por {person(cert.issuer)}."
    elif self_made:
        trust = "sin acreditar: el certificado lo creó el propio firmante, y cualquiera puede poner cualquier nombre."
    else:
        trust = f"sin confirmar: Windows no reconoce el certificado, emitido por {person(cert.issuer)}, o ya no es válido."
    details.append(f"Identidad {trust}")
    if stamp and stamp.valid and stamp.intact:
        known = "" if stamp.trusted else ", de un servicio que Windows no reconoce"
        details.append(f"Fecha: {when(stamp.timestamp)}, con sello de tiempo{known}.")
    elif stamp:
        details.append("Fecha: el sello de tiempo no es válido.")
    elif status.signer_reported_dt:
        details.append(f"Fecha: {when(status.signer_reported_dt)}, según el reloj del firmante.")
    else:
        details.append("Fecha: no consta.")
    reason = sig.sig_object.get("/Reason")
    if reason:
        details.append(f"Motivo: {reason}")
    return person(cert.subject), verdict, details


def verify_signatures(files, o, out):
    import logging

    from pyhanko.pdf_utils.reader import PdfFileReader
    # Untrusted certificates are an expected answer here, not something to log with people's names.
    for library in ("pyhanko", "pyhanko_certvalidator"):
        logging.getLogger(library).setLevel(logging.CRITICAL + 1)
    roots, others = windows_certificates()
    report = []
    for path, name in files:
        progress(f"Comprobando {name}")
        open_pdf(path).close()
        with open(path, "rb") as f:
            try:
                signatures = PdfFileReader(f, strict=False).embedded_regular_signatures
            except Exception as e:
                raise UserError(f"No se pudieron leer las firmas de «{name}». El archivo puede estar dañado.") from e
            lines = [f"# {name}", ""]
            if not signatures:
                lines.append("No tiene firmas digitales. Una firma dibujada es solo una imagen y no se puede comprobar.")
            for n, sig in enumerate(signatures, 1):
                try:
                    who, verdict, details = check_signature(sig, roots, others)
                except Exception:
                    who, verdict, details = "desconocido", "NO SE PUDO COMPROBAR: el formato no se reconoce.", []
                lines += [f"Firma {n}: {who}", verdict, *(f"- {d}" for d in details), ""]
            report.append("\n".join(lines).strip())
    body = "\n\n".join(report)
    if "Firma 1:" in body:
        body += "\n\nNo se consulta en internet si un certificado fue revocado."
    dest = target(out, files[0][1] if len(files) == 1 else "firmas", "_firmas", ".md")
    dest.write_text(body, encoding="utf-8")
    note(out, body)
    return [dest]


def self_signed(who):
    if not who:
        raise UserError("Escribe el nombre del firmante para crear el certificado.")
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import pkcs12
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, who[:64])])
    now = datetime.now(timezone.utc)
    usage = x509.KeyUsage(True, True, False, False, False, False, False, False, False)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=1095)).add_extension(usage, critical=True)
            .sign(key, hashes.SHA256()))
    return pkcs12.serialize_key_and_certificates(b"pliego", key, cert, None, serialization.NoEncryption())
