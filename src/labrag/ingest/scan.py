"""Escaneo de la carpeta de documentacion.

Recorre DOCS_PATH y sus subcarpetas, incorpora lo que no este ya indexado y
lanza lo que haga falta detras: troceado (en la propia ingesta) y vectorizacion.

Va en segundo plano con estado consultable, no en la peticion HTTP: un escaneo
de una carpeta grande son minutos —extraer texto de PDFs y vectorizar miles de
fragmentos— y bloquear el navegador todo ese rato no es opcion. La interfaz
pregunta por el estado y muestra el avance.

La deduplicacion no es cosa de aqui: la ingesta ya descarta por sha256, asi que
volver a escanear la misma carpeta no duplica nada ni gasta trabajo.
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from .. import config, db
from . import pipeline
from .upload import safe_doc_type

log = logging.getLogger("labrag.scan")

_cerrojo = threading.Lock()

# Estado del ultimo escaneo (o del que esta en curso). En memoria del proceso:
# es informacion de progreso, no datos que haya que conservar.
_estado: dict = {
    "running": False,
    "started_at": None,
    "finished_at": None,
    "path": None,
    "total": 0,
    "processed": 0,
    "ingested": 0,
    "skipped": 0,
    "relocated": 0,
    "failed": 0,
    "current": None,
    "results": [],
    "error": None,
    "vectorized": 0,
}


def estado() -> dict:
    """Copia del estado actual. La lista de resultados se recorta."""
    copia = dict(_estado)
    # Solo los que aportan algo: lo incorporado y lo que fallo. Una carpeta con
    # 500 ficheros ya indexados no tiene que devolver 500 lineas de "skipped".
    copia["results"] = [
        r
        for r in _estado["results"]
        if r["status"] in ("ingested", "failed", "relocated")
    ][-100:]
    return copia


def tipo_por_carpeta(fichero: Path, raiz: Path) -> str | None:
    """El tipo sale del primer subdirectorio, igual que en la ingesta manual.

    DOCS_PATH/convenio/2024/x.pdf -> "convenio"
    """
    try:
        rel = fichero.resolve().relative_to(raiz.resolve())
    except ValueError:
        return None
    return safe_doc_type(rel.parts[0]) if len(rel.parts) > 1 else None


def escanear(vectorizar=None) -> dict:
    """Recorre DOCS_PATH e incorpora lo nuevo. Devuelve el estado final."""
    if not _cerrojo.acquire(blocking=False):
        log.info("ya hay un escaneo en marcha")
        return estado()

    raiz = config.DOCS_PATH
    try:
        _estado.update(
            running=True, started_at=time.time(), finished_at=None, path=str(raiz),
            total=0, processed=0, ingested=0, skipped=0, relocated=0, failed=0,
            current=None, results=[], error=None, vectorized=0,
        )

        if not raiz.is_dir():
            _estado["error"] = f"no existe la carpeta {raiz}"
            log.error("%s", _estado["error"])
            return estado()

        ficheros = pipeline.discover(raiz)
        _estado["total"] = len(ficheros)
        log.info("escaneando %s: %s ficheros soportados", raiz, len(ficheros))

        with db.connect() as conn:
            for fichero in ficheros:
                _estado["current"] = fichero.name
                resultado = pipeline.ingest_file(
                    conn, fichero, tipo_por_carpeta(fichero, raiz), force=False
                )
                _estado[resultado] += 1
                _estado["processed"] += 1
                _estado["results"].append(
                    {"file": str(fichero.relative_to(raiz)), "status": resultado}
                )

        _estado["current"] = None
        if (_estado["ingested"] or _estado["relocated"]) and vectorizar is not None:
            # Los vectores se generan aqui mismo y no en otra tarea de fondo:
            # asi el estado del escaneo refleja el trabajo completo y la
            # interfaz sabe cuando ha terminado de verdad.
            _estado["current"] = "vectorizando"
            _estado["vectorized"] = vectorizar()
    except Exception as exc:
        log.exception("el escaneo fallo")
        _estado["error"] = str(exc)[:300]
    finally:
        _estado.update(running=False, finished_at=time.time(), current=None)
        _cerrojo.release()
    return estado()
