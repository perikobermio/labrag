"""Relleno de vectores.

    PYTHONPATH=src python -m labrag.embed          # solo lo que falta
    PYTHONPATH=src python -m labrag.embed --all    # todo, tras cambiar modelo

Es idempotente: procesa los fragmentos con `embedding IS NULL` o generados con
otro modelo. Al terminar crea el indice HNSW si no existe — a proposito
DESPUES de rellenar, porque construirlo sobre una columna vacia e ir
insertando es notablemente mas lento.
"""
from __future__ import annotations

import argparse
import logging
import sys
import time

import psycopg

from . import config, db
from .embeddings import Embedder, EmbedderUnavailable, get_embedder
from .lang import solo_castellano

log = logging.getLogger("labrag.embed")

# m y ef_construction: valores de referencia de pgvector para corpus de miles
# a cientos de miles de filas. Mas altos = indice mejor y mas lento de crear.
_CREAR_INDICE = """
CREATE INDEX IF NOT EXISTS chunks_embedding_hnsw
    ON chunks USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64)
"""


def pendientes(conn: psycopg.Connection, modelo: str, todos: bool) -> int:
    if todos:
        return conn.execute("SELECT count(*) AS n FROM chunks").fetchone()["n"]
    return conn.execute(
        "SELECT count(*) AS n FROM chunks "
        "WHERE embedding IS NULL OR embed_model IS DISTINCT FROM %s",
        (modelo,),
    ).fetchone()["n"]


def lote(
    conn: psycopg.Connection, modelo: str, todos: bool, tamanio: int, desde: int
) -> list[dict]:
    """Siguiente lote, paginando por id.

    La paginacion es por `id > desde` y no por OFFSET ni por "lo que sigue
    pendiente": con --all las filas ya procesadas siguen cumpliendo la
    condicion, y sin este cursor el bucle se quedaba dando vueltas sobre el
    primer lote (o terminaba tras uno solo).
    """
    condicion = (
        "TRUE" if todos
        else "(embedding IS NULL OR embed_model IS DISTINCT FROM %(modelo)s)"
    )
    return conn.execute(
        f"SELECT id, content, content_embed FROM chunks "
        f"WHERE id > %(desde)s AND {condicion} ORDER BY id LIMIT %(n)s",
        {"modelo": modelo, "n": tamanio, "desde": desde},
    ).fetchall()


def texto_a_vectorizar(fila: dict) -> str:
    """El texto filtrado si esta, y si no se calcula al paso.

    Asi los fragmentos ya troceados antes de la FASE 6 no obligan a
    retrocear todo el corpus.
    """
    return fila["content_embed"] or solo_castellano(fila["content"])


def escribir(
    conn: psycopg.Connection, filas: list[dict], vectores, textos: list[str], modelo: str
) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            "UPDATE chunks SET embedding = %s, embed_model = %s, "
            "content_embed = %s WHERE id = %s",
            [
                (v, modelo, t, f["id"])
                for f, v, t in zip(filas, vectores, textos)
            ],
        )
    conn.commit()


def rellenar(embedder: Embedder, todos: bool = False, tamanio: int = 200) -> int:
    hechos = 0
    with db.connect() as conn:
        total = pendientes(conn, embedder.model, todos)
        if not total:
            log.info("todos los fragmentos tienen vector de %s", embedder.model)
            return 0
        log.info("%s fragmentos por procesar con %s", total, embedder.model)
        inicio = time.perf_counter()

        desde = 0
        while True:
            filas = lote(conn, embedder.model, todos, tamanio, desde)
            if not filas:
                break
            textos = [texto_a_vectorizar(f) for f in filas]
            vectores = embedder.embed_passages(textos)
            escribir(conn, filas, vectores, textos, embedder.model)
            desde = filas[-1]["id"]
            hechos += len(filas)
            transcurrido = time.perf_counter() - inicio
            ritmo = hechos / max(transcurrido, 0.01)
            queda = (total - hechos) / max(ritmo, 0.01)
            log.info(
                "%s/%s (%.0f frag/s, quedan ~%.0f s)", hechos, total, ritmo, queda
            )

        log.info("creando el indice HNSW (puede tardar)")
        inicio_indice = time.perf_counter()
        conn.execute(_CREAR_INDICE)
        conn.commit()
        log.info("indice listo en %.1f s", time.perf_counter() - inicio_indice)
    return hechos


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Relleno de vectores (FASE 6)")
    parser.add_argument(
        "--all", action="store_true", help="re-embedda todo (tras cambiar de modelo)"
    )
    parser.add_argument("--batch", type=int, default=200, help="filas por lote de BD")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(levelname)-7s %(message)s", stream=sys.stderr
    )
    db.migrate()
    try:
        embedder = get_embedder()
    except EmbedderUnavailable as exc:
        log.error("%s", exc)
        return 2
    log.info(
        "modelo=%s proveedor=%s dim=%s", embedder.model, embedder.provider, embedder.dim
    )
    rellenar(embedder, todos=args.all, tamanio=args.batch)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
