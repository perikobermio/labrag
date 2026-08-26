"""Extraccion de texto. Un loader por extension.

Todos devuelven `LoadedDocument` con el texto separado por pagina. Cuando el
formato no tiene paginas (DOCX, TXT, MD) se emite una unica pagina 1 y se
anota `paginated: false` en `meta`: asi la FASE 8 sabe que no puede prometer
un numero de pagina fiable.
"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from ..models import LoadedDocument, Page

log = logging.getLogger(__name__)

SUPPORTED = {".pdf", ".docx", ".txt", ".md"}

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


def _load_pdf(path: Path) -> tuple[list[Page], dict]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    pages = []
    for i, page in enumerate(reader.pages, start=1):
        content = _clean(page.extract_text() or "")
        if content:
            pages.append(Page(page_no=i, content=content))
    info = reader.metadata or {}
    meta = {
        "paginated": True,
        "pdf_pages_total": len(reader.pages),
        "pdf_title": (info.get("/Title") or "").strip() or None,
    }
    return pages, meta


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


_LOADERS = {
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
    if ext == ".pdf" and chars / len(pages) < MIN_CHARS_PER_PAGE:
        log.warning(
            "%s: solo %.0f caracteres por pagina; probablemente escaneado "
            "(necesitaria OCR)",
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
    return LoadedDocument(
        source_path=str(path),
        title=title,
        sha256=sha256_file(path),
        doc_type=doc_type,
        pages=pages,
        meta=meta,
    )
