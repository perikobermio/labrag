"""Persistencia de fragmentos y CLI de retroceado.

    python -m labrag.ingest.chunk_store            # trocea lo que falte
    python -m labrag.ingest.chunk_store --all      # retrocea todo
    python -m labrag.ingest.chunk_store --doc-id 3

El retroceado es destructivo por documento (borra sus chunks y los rehace) y
por eso va en una transaccion por documento: cambiar los parametros del
chunker es algo que se hara varias veces mientras se afina.
"""
from __future__ import annotations

import argparse
import logging
import sys

import psycopg

from .. import db
from ..lang import solo_castellano
from ..models import Page
from .chunker import chunk_document

log = logging.getLogger("labrag.chunk")


def load_pages(conn: psycopg.Connection, document_id: int) -> list[Page]:
    rows = conn.execute(
        "SELECT page_no, content FROM document_pages WHERE document_id = %s "
        "ORDER BY page_no",
        (document_id,),
    ).fetchall()
    return [Page(page_no=r["page_no"], content=r["content"]) for r in rows]


def chunk_one(conn: psycopg.Connection, document_id: int) -> int:
    """Rehace los fragmentos de un documento. Devuelve cuantos ha escrito."""
    chunks = chunk_document(load_pages(conn, document_id))
    with conn.transaction():
        conn.execute("DELETE FROM chunks WHERE document_id = %s", (document_id,))
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO chunks (document_id, ord, content, content_embed,
                                    heading_path, page_from, page_to,
                                    token_count, char_count)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                [
                    (
                        document_id,
                        c.ord,
                        c.content,
                        # Lo que se vectoriza: sin las lineas en euskera. El
                        # contenido mostrado y citado sigue siendo completo.
                        solo_castellano(c.content),
                        c.heading_path,
                        c.page_from,
                        c.page_to,
                        c.token_count,
                        c.char_count,
                    )
                    for c in chunks
                ],
            )
    conn.commit()
    return len(chunks)


def pending_documents(conn: psycopg.Connection, todos: bool) -> list[int]:
    sql = "SELECT id FROM documents"
    if not todos:
        sql += " WHERE NOT EXISTS (SELECT 1 FROM chunks c WHERE c.document_id = documents.id)"
    return [r["id"] for r in conn.execute(sql + " ORDER BY id").fetchall()]


def sample(n: int) -> int:
    """Imprime fragmentos al azar con su cita, para revision humana."""
    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT d.title, c.heading_path, c.page_from, c.page_to,
                   c.token_count, c.content
              FROM chunks c JOIN documents d ON d.id = c.document_id
             ORDER BY random() LIMIT %s
            """,
            (n,),
        ).fetchall()
    if not rows:
        print("no hay fragmentos: ejecuta primero la ingesta")
        return 1
    for i, r in enumerate(rows, start=1):
        paginas = (
            f"p.{r['page_from']}"
            if r["page_from"] == r["page_to"]
            else f"p.{r['page_from']}-{r['page_to']}"
        )
        print(f"\n--- {i}/{len(rows)} · {r['title']} · {r['heading_path']} · "
              f"{paginas} · {r['token_count']} tokens")
        print(r["content"])
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Troceado de documentos (FASE 2)")
    parser.add_argument("--doc-id", type=int, help="trocea solo este documento")
    parser.add_argument(
        "--all", action="store_true", help="retrocea tambien los ya troceados"
    )
    parser.add_argument(
        "--sample",
        type=int,
        metavar="N",
        help="no trocea: imprime N fragmentos al azar para revisarlos a mano "
        "(criterio de salida de la FASE 2)",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(levelname)-7s %(message)s", stream=sys.stderr
    )

    if args.sample:
        return sample(args.sample)

    db.migrate()

    total = 0
    with db.connect() as conn:
        ids = [args.doc_id] if args.doc_id else pending_documents(conn, args.all)
        if not ids:
            log.info("nada que trocear")
            return 0
        for doc_id in ids:
            n = chunk_one(conn, doc_id)
            total += n
            log.info("documento %s: %s fragmentos", doc_id, n)
    log.info("total: %s fragmentos en %s documentos", total, len(ids))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
