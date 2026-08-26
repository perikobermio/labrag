"""Cache de respuestas generadas.

La clave incluye el estado del corpus: si se ingiere, se retrocea o se
re-vectoriza algo, las claves antiguas dejan de coincidir y las respuestas se
regeneran solas. No hace falta invalidar a mano ni acordarse de hacerlo.
"""
from __future__ import annotations

import hashlib
import json
import logging
import unicodedata

import psycopg

log = logging.getLogger("labrag.cache")


def version_corpus(conn: psycopg.Connection) -> str:
    """Huella del estado del corpus: cambia si cambia lo que se puede buscar."""
    fila = conn.execute(
        "SELECT count(*) AS n, coalesce(max(id), 0) AS ultimo, "
        "count(*) FILTER (WHERE embedding IS NOT NULL) AS vectores, "
        "coalesce(min(embed_model), '') AS modelo FROM chunks"
    ).fetchone()
    return f"{fila['n']}:{fila['ultimo']}:{fila['vectores']}:{fila['modelo']}"


def _normalizar(pregunta: str) -> str:
    """"¿Cuántas VACACIONES tengo?" y "cuantas vacaciones tengo" son la misma."""
    sin_tildes = "".join(
        c for c in unicodedata.normalize("NFD", pregunta.lower())
        if unicodedata.category(c) != "Mn"
    )
    return " ".join(sin_tildes.split()).strip(" ?!¿¡.")


def clave(conn: psycopg.Connection, pregunta: str, **parametros) -> str:
    partes = [_normalizar(pregunta), version_corpus(conn)]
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
