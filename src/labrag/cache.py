"""Cache de respuestas generadas.

La clave incluye dos cosas, y la segunda se aprendio de un fallo real:

1. **El estado del corpus**: si se ingiere, se retrocea o se re-vectoriza algo,
   las claves antiguas dejan de coincidir.
2. **La version del comportamiento**: el prompt del sistema y la logica de
   recuperacion. Sin esto, tras arreglar un fallo de respuesta la cache seguia
   sirviendo la respuesta MALA — que es exactamente lo que paso al corregir el
   "no lo encuentro" de las peticiones de resumen.

El prompt entra por su hash, asi que editarlo invalida solo; los cambios de
logica hay que reflejarlos subiendo VERSION_LOGICA.
"""
from __future__ import annotations

import hashlib
import json
import logging
import unicodedata

import psycopg

from .generation.base import SYSTEM_PROMPT

log = logging.getLogger("labrag.cache")

# Subir a mano cuando cambie COMO se responde sin que cambie el prompt:
# recuperacion, ampliacion de consultas de seguimiento, acotado por documento...
# El prompt no hace falta: entra por su hash.
VERSION_LOGICA = "2"


def version_comportamiento() -> str:
    """Huella de lo que determina la respuesta, aparte del corpus."""
    huella = hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest()[:12]
    return f"{VERSION_LOGICA}:{huella}"


def version_corpus(conn: psycopg.Connection) -> str:
    """Huella del estado del corpus: cambia si cambia lo que se puede buscar."""
    fila = conn.execute(
        "SELECT count(*) AS n, coalesce(max(id), 0) AS ultimo, "
        "count(*) FILTER (WHERE embedding IS NOT NULL) AS vectores, "
        "coalesce(min(embed_model), '') AS modelo FROM chunks"
    ).fetchone()
    # Las fechas de los documentos deciden que se da por vigente: corregir
    # una desde el arbol tambien debe regenerar las respuestas.
    fechas = conn.execute(
        "SELECT coalesce(md5(string_agg(id || ':' || coalesce(document_date::text, ''), "
        "',' ORDER BY id)), '') AS h FROM documents"
    ).fetchone()["h"][:12]
    return f"{fila['n']}:{fila['ultimo']}:{fila['vectores']}:{fila['modelo']}:{fechas}"


def _normalizar(pregunta: str) -> str:
    """"¿Cuántas VACACIONES tengo?" y "cuantas vacaciones tengo" son la misma."""
    sin_tildes = "".join(
        c for c in unicodedata.normalize("NFD", pregunta.lower())
        if unicodedata.category(c) != "Mn"
    )
    return " ".join(sin_tildes.split()).strip(" ?!¿¡.")


def clave(conn: psycopg.Connection, pregunta: str, **parametros) -> str:
    partes = [_normalizar(pregunta), version_corpus(conn), version_comportamiento()]
    partes += [f"{k}={v}" for k, v in sorted(parametros.items())]
    return hashlib.sha256("|".join(partes).encode()).hexdigest()


def leer(conn: psycopg.Connection, clave_: str) -> dict | None:
    fila = conn.execute(
        "UPDATE answer_cache SET usos = usos + 1, used_at = now() "
        "WHERE clave = %s RETURNING respuesta",
        (clave_,),
    ).fetchone()
    conn.commit()
    if fila:
        log.info("respuesta servida de cache")
        return fila["respuesta"]
    return None


def guardar(
    conn: psycopg.Connection, clave_: str, pregunta: str, payload: dict, modelo: str
) -> None:
    conn.execute(
        "INSERT INTO answer_cache (clave, pregunta, respuesta, modelo) "
        "VALUES (%s, %s, %s, %s) ON CONFLICT (clave) DO NOTHING",
        (clave_, pregunta, json.dumps(payload), modelo),
    )
    conn.commit()


def vaciar(conn: psycopg.Connection) -> int:
    fila = conn.execute(
        "WITH borradas AS (DELETE FROM answer_cache RETURNING 1) "
        "SELECT count(*) AS n FROM borradas"
    ).fetchone()
    conn.commit()
    return fila["n"]
