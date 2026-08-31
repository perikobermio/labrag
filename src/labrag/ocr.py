"""OCR de PDFs escaneados.

Se apoya en `ocrmypdf` (que a su vez usa tesseract) y no en llamadas directas a
tesseract por una razon concreta: ocrmypdf **anade una capa de texto al PDF sin
tocar las paginas**, de modo que despues se extrae con el mismo codigo de
siempre y la correspondencia pagina-a-pagina se conserva. Eso importa: el numero
de pagina de una cita sale de ahi.

`--skip-text` deja intactas las paginas que ya tienen texto, asi que un PDF
mixto (portada digital + anexos escaneados) se resuelve en una sola pasada sin
estropear lo que ya era bueno.

Requisitos, todos comprobables en caliente:
- el binario `ocrmypdf`
- los datos de idioma de tesseract (spa, eus...). Si el sistema no los trae, se
  descargan a una carpeta propia y se apunta TESSDATA_PREFIX ahi: no hace falta
  ser root.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import config

log = logging.getLogger("labrag.ocr")


class OcrNoDisponible(Exception):
    """Falta el binario o los datos de idioma."""


def _entorno() -> dict:
    entorno = dict(os.environ)
    if config.TESSDATA_PREFIX:
        entorno["TESSDATA_PREFIX"] = str(config.TESSDATA_PREFIX)
    return entorno


def idiomas_disponibles() -> set[str]:
    if not shutil.which("tesseract"):
        return set()
    try:
        salida = subprocess.run(
            ["tesseract", "--list-langs"],
            capture_output=True, text=True, timeout=30, env=_entorno(),
        )
    except (OSError, subprocess.SubprocessError):
        return set()
    # La primera linea es un encabezado; el resto, un idioma por linea.
    return {l.strip() for l in salida.stdout.splitlines()[1:] if l.strip()}


def comprobar() -> dict:
    """Estado del OCR, para /health y para explicar por que no se aplica."""
    pedidos = {l for l in config.OCR_LANGS.split("+") if l}
    disponibles = idiomas_disponibles()
    faltan = sorted(pedidos - disponibles)
    binario = shutil.which("ocrmypdf")
    return {
        "enabled": config.OCR_ENABLED,
        "usable": bool(config.OCR_ENABLED and binario and not faltan),
        "ocrmypdf": binario,
        "langs": config.OCR_LANGS,
        "missing_langs": faltan,
        "tessdata": str(config.TESSDATA_PREFIX or ""),
    }


def ocr_pdf(origen: Path) -> Path:
    """Devuelve un PDF nuevo con capa de texto. No modifica el original."""
    estado = comprobar()
    if not estado["usable"]:
        raise OcrNoDisponible(
            f"OCR no usable: {estado}" if estado["enabled"] else "OCR desactivado"
        )

    destino = Path(tempfile.mkdtemp(prefix="labrag-ocr-")) / f"{origen.stem}.ocr.pdf"
    orden = [
        "ocrmypdf",
        "--skip-text",          # no toca las paginas que ya tienen texto
        "--language", config.OCR_LANGS,
        "--output-type", "pdf",  # sin PDF/A: mas rapido y no hace falta
        "--optimize", "0",       # el fichero es temporal; comprimir es tiempo perdido
        "--quiet",
        str(origen),
        str(destino),
    ]
    if config.OCR_ROTATE:
        # Muchos escaneos vienen girados; sin esto el OCR devuelve basura.
        orden.insert(1, "--rotate-pages")
    if config.OCR_DESKEW:
        orden.insert(1, "--deskew")

    log.info("OCR de %s (%s)", origen.name, config.OCR_LANGS)
    try:
        proceso = subprocess.run(
            orden, capture_output=True, text=True,
            timeout=config.OCR_TIMEOUT, env=_entorno(),
        )
    except subprocess.TimeoutExpired as exc:
        shutil.rmtree(destino.parent, ignore_errors=True)
        raise OcrNoDisponible(
            f"el OCR de {origen.name} paso de {config.OCR_TIMEOUT:.0f} s"
        ) from exc

    if proceso.returncode != 0 or not destino.is_file():
        shutil.rmtree(destino.parent, ignore_errors=True)
        raise OcrNoDisponible(
            f"ocrmypdf fallo ({proceso.returncode}): "
            f"{(proceso.stderr or '').strip()[:300]}"
        )
    return destino
