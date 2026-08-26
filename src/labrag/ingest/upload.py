"""Recepcion de ficheros subidos desde la web.

Los ficheros se guardan en `DOCS_PATH/<doc_type>/` y se ingieren en el acto,
de modo que quedan consultables sin pasos manuales.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from pathlib import Path

from .. import config
from . import loaders

log = logging.getLogger("labrag.upload")

_SLUG = re.compile(r"[^a-z0-9._-]+")


class RejectedUpload(Exception):
    """El fichero no se acepta: extension, nombre o tamano."""


def safe_name(filename: str) -> str:
    """Nombre de fichero seguro: sin rutas, sin acentos, sin sorpresas.

    Es la defensa contra `../../etc/passwd` y contra nombres que rompan el
    sistema de ficheros del NAS.
    """
    base = Path(filename or "").name  # descarta cualquier componente de ruta
    base = unicodedata.normalize("NFKD", base).encode("ascii", "ignore").decode()
    base = _SLUG.sub("-", base.lower()).strip("-.")
    if not base or base.startswith("."):
        raise RejectedUpload(f"nombre de fichero no valido: {filename!r}")
    return base


def safe_doc_type(doc_type: str | None) -> str | None:
    if not doc_type:
        return None
    limpio = _SLUG.sub("-", doc_type.lower()).strip("-.")
    if not limpio:
        raise RejectedUpload(f"tipo de documento no valido: {doc_type!r}")
    return limpio


def target_path(filename: str, doc_type: str | None) -> Path:
    """Ruta destino dentro de DOCS_PATH, sin colisiones."""
    nombre = safe_name(filename)
    if Path(nombre).suffix.lower() not in loaders.SUPPORTED:
        raise RejectedUpload(
            f"{nombre}: solo se aceptan {', '.join(sorted(loaders.SUPPORTED))}"
        )

    carpeta = config.DOCS_PATH / (safe_doc_type(doc_type) or "")
    carpeta.mkdir(parents=True, exist_ok=True)

    destino = carpeta / nombre
    # Si ya existe un fichero con ese nombre pero otro contenido, se conserva
    # el anterior y este entra numerado: la deduplicacion real es por hash.
    if destino.exists():
        raiz, sufijo = destino.stem, destino.suffix
        for i in range(2, 1000):
            candidato = carpeta / f"{raiz}-{i}{sufijo}"
            if not candidato.exists():
                return candidato
        raise RejectedUpload(f"{nombre}: demasiadas versiones del mismo nombre")
    return destino


def save(content: bytes, filename: str, doc_type: str | None) -> Path:
    limite = config.MAX_UPLOAD_MB * 1024 * 1024
    if not content:
        raise RejectedUpload(f"{filename}: fichero vacio")
    if len(content) > limite:
        raise RejectedUpload(
            f"{filename}: {len(content) / 1e6:.1f} MB supera el limite de "
            f"{config.MAX_UPLOAD_MB} MB"
        )
    destino = target_path(filename, doc_type)
    destino.write_bytes(content)
    log.info("guardado %s (%.1f kB)", destino, len(content) / 1024)
    return destino
