"""Extraccion de texto. Un loader por extension.

Todos devuelven `LoadedDocument` con el texto separado por pagina. Cuando el
formato no tiene paginas (DOCX, TXT, MD) se emite una unica pagina 1 y se
anota `paginated: false` en `meta`: asi la FASE 8 sabe que no puede prometer
un numero de pagina fiable.
"""
from __future__ import annotations

import hashlib
import logging
import shutil
from pathlib import Path

from .. import config, ocr
from . import fechas, imagenes
from ..models import LoadedDocument, Page

log = logging.getLogger(__name__)

SUPPORTED = {".pdf", ".docx", ".txt", ".md"} | imagenes.EXTENSIONES

# Por debajo de esta media de caracteres por pagina damos por hecho que el PDF
# es un escaneo sin capa de texto: haria falta OCR, que no es de esta fase.
MIN_CHARS_PER_PAGE = 100


class UnsupportedFormat(Exception):
    pass


class EmptyDocument(Exception):
    """El fichero no tiene texto extraible (tipicamente, un PDF escaneado)."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _clean(text: str) -> str:
    """Normaliza saltos y espacios sin destruir los parrafos."""
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").split("\n")]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def _extraer_pdf(path: Path) -> tuple[list[Page], int, str | None]:
    """Paginas con texto, total de paginas y titulo incrustado."""
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    pages = []
    for i, page in enumerate(reader.pages, start=1):
        content = _clean(page.extract_text() or "")
        if content:
            pages.append(Page(page_no=i, content=content))
    info = reader.metadata or {}
    return pages, len(reader.pages), (info.get("/Title") or "").strip() or None


# Caracteres a partir de los cuales se considera que una pagina TIENE capa de
# texto. Un escaneo devuelve 0; un PDF digital, decenas o cientos.
_TEXTO_MINIMO_POR_PAGINA = 20
# Si menos de esta proporcion de paginas tiene texto, el PDF es un escaneo (o
# un mixto con muchos anexos escaneados) y merece OCR.
_PROPORCION_CON_TEXTO = 0.5


def _sin_capa_de_texto(pages: list[Page], total: int) -> bool:
    """¿El PDF parece un escaneo?

    Se mide por la PROPORCION DE PAGINAS CON TEXTO, no por caracteres por
    pagina. La primera version usaba el promedio de caracteres, y un documento
    corto pero perfectamente digital (un memorandum de dos frases) entraba en
    la rama de OCR: trabajo de minutos para no ganar nada. Lo que distingue un
    escaneo no es tener poco texto, es no tener NINGUNO.
    """
    if not total:
        return False
    con_texto = sum(1 for p in pages if len(p.content) >= _TEXTO_MINIMO_POR_PAGINA)
    return con_texto / total < _PROPORCION_CON_TEXTO


def _load_pdf(path: Path) -> tuple[list[Page], dict]:
    pages, total, titulo = _extraer_pdf(path)
    meta = {"paginated": True, "pdf_pages_total": total, "pdf_title": titulo}

    if not _sin_capa_de_texto(pages, total):
        return pages, meta

    # Escaneo (o PDF mixto con anexos escaneados): se le anade capa de texto y
    # se vuelve a extraer con el mismo codigo. ocrmypdf conserva las paginas,
    # asi que la correspondencia pagina-a-pagina —y el numero de pagina de las
    # citas— sigue siendo valida.
    if not config.OCR_ENABLED:
        log.warning(
            "%s: parece escaneado y OCR_ENABLED=false; se indexara lo poco que "
            "tenga (%s paginas con texto de %s)",
            path.name, len(pages), total,
        )
        meta["suspect_scanned"] = True
        return pages, meta

    temporal = None
    try:
        temporal = ocr.ocr_pdf(path)
        con_ocr, _, _ = _extraer_pdf(temporal)
    except ocr.OcrNoDisponible as exc:
        log.warning("%s: no se pudo aplicar OCR (%s)", path.name, exc)
        meta.update(suspect_scanned=True, ocr_error=str(exc)[:200])
        return pages, meta
    finally:
        if temporal is not None:
            shutil.rmtree(temporal.parent, ignore_errors=True)

    ganancia = sum(len(p.content) for p in con_ocr) - sum(len(p.content) for p in pages)
    log.info(
        "%s: OCR aplicado, %s paginas con texto (%+d caracteres)",
        path.name, len(con_ocr), ganancia,
    )
    meta.update(ocr=True, ocr_langs=config.OCR_LANGS, ocr_gain_chars=ganancia)
    # Si el OCR no aporto nada, se queda lo que habia: no tiene sentido
    # sustituir texto real por el resultado de un OCR vacio.
    return (con_ocr if ganancia > 0 else pages), meta


def _load_docx(path: Path) -> tuple[list[Page], dict]:
    import docx

    doc = docx.Document(str(path))
    text = _clean("\n".join(p.text for p in doc.paragraphs))
    pages = [Page(page_no=1, content=text)] if text else []
    return pages, {"paginated": False}


def _load_text(path: Path) -> tuple[list[Page], dict]:
    text = _clean(path.read_text(encoding="utf-8", errors="replace"))
    pages = [Page(page_no=1, content=text)] if text else []
    return pages, {"paginated": False}


def _load_imagen(path: Path) -> tuple[list[Page], dict]:
    """Una foto suelta: se convierte en un PDF de una pagina y se lee como un
    escaneo (OCR incluido). El fichero original no se toca."""
    import tempfile

    temporal = Path(tempfile.mkdtemp(prefix="labrag-foto-"))
    try:
        pdf = imagenes.a_pdf(path, temporal / f"{path.stem}.pdf")
        pages, meta = _load_pdf(pdf)
    finally:
        shutil.rmtree(temporal, ignore_errors=True)
    meta["from_image"] = True
    meta.pop("pdf_title", None)
    return pages, meta


_LOADERS = {
    **{ext: _load_imagen for ext in imagenes.EXTENSIONES},
    ".pdf": _load_pdf,
    ".docx": _load_docx,
    ".txt": _load_text,
    ".md": _load_text,
}


def load(path: Path, doc_type: str | None = None) -> LoadedDocument:
    ext = path.suffix.lower()
    if ext not in _LOADERS:
        raise UnsupportedFormat(f"{path.name}: extension {ext} no soportada")

    pages, meta = _LOADERS[ext](path)
    if not pages:
        raise EmptyDocument(f"{path.name}: sin texto extraible")

    chars = sum(len(p.content) for p in pages)
    if (ext == ".pdf" or meta.get("from_image")) and not meta.get("ocr") and chars / len(pages) < MIN_CHARS_PER_PAGE:
        log.warning(
            "%s: solo %.0f caracteres por pagina despues de intentarlo todo",
            path.name,
            chars / len(pages),
        )
        meta["suspect_scanned"] = True

    # El titulo sale del NOMBRE DEL FICHERO, no del que lleva incrustado el PDF.
    # Caso real: un PDF cuyo contenido es el protocolo contra el acoso laboral
    # traia dentro "ANEXO III: Calendario de trabajo" (plantilla reutilizada sin
    # actualizar la metadata), y la cita mostraba un documento equivocado. El
    # nombre del fichero es lo que la persona reconoce y controla; el titulo
    # incrustado se conserva en meta por si hace falta.
    title = path.stem.replace("_", " ").strip()
    meta["extension"] = ext
    fecha, origen = fechas.fecha_documento(path, pages)
    meta["date_source"] = origen
    return LoadedDocument(
        source_path=config.ruta_guardada(path),
        title=title,
        sha256=sha256_file(path),
        doc_type=doc_type,
        pages=pages,
        meta=meta,
        document_date=fecha,
    )
