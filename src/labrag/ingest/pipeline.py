"""CLI de ingesta.

    python -m labrag.ingest.pipeline data/raw
    python -m labrag.ingest.pipeline data/raw/convenio.pdf --doc-type convenio
    python -m labrag.ingest.pipeline data/raw --force   # reingiere todo

Idempotente por sha256: un fichero ya ingerido se salta. Si el contenido
cambia, el hash cambia y entra como documento nuevo (la version antigua se
marca como superseded en su `meta`, no se borra).
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

import psycopg

from .. import config, db
from ..models import LoadedDocument
from . import loaders
from .chunk_store import chunk_one

log = logging.getLogger("labrag.ingest")


def discover(target: Path) -> list[Path]:
    if target.is_file():
        return [target]
    return sorted(
        p
        for p in target.rglob("*")
        if p.is_file() and p.suffix.lower() in loaders.SUPPORTED
    )


def infer_doc_type(path: Path, base: Path) -> str | None:
    """Usa el primer subdirectorio bajo la raiz como tipo de documento.

    data/raw/convenio/etb_2024.pdf -> "convenio"
    """
    try:
        rel = path.resolve().relative_to(base.resolve())
    except ValueError:
        return None
    return rel.parts[0] if len(rel.parts) > 1 else None


def _mark_superseded(conn: psycopg.Connection, doc: LoadedDocument) -> None:
    """Marca versiones anteriores del mismo fichero como sustituidas."""
    conn.execute(
        """
        UPDATE documents
           SET meta = meta || jsonb_build_object('superseded', true)
         WHERE source_path = %s
           AND sha256 <> %s
           AND NOT (meta ? 'superseded')
        """,
        (doc.source_path, doc.sha256),
    )


def insert_document(conn: psycopg.Connection, doc: LoadedDocument) -> int:
    row = conn.execute(
        """
        INSERT INTO documents
            (source_path, title, doc_type, sha256, page_count, char_count, meta,
             document_date)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (
            doc.source_path,
            doc.title,
            doc.doc_type,
            doc.sha256,
            doc.page_count,
            doc.char_count,
            json.dumps(doc.meta),
            doc.document_date,
        ),
    ).fetchone()
    doc_id = row["id"]

    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO document_pages (document_id, page_no, content) "
            "VALUES (%s, %s, %s)",
            [(doc_id, p.page_no, p.content) for p in doc.pages],
        )
    return doc_id


def ingest_file(
    conn: psycopg.Connection,
    path: Path,
    doc_type: str | None,
    force: bool,
    chunk: bool = True,
    relocate: bool = True,
) -> str:
    """Devuelve 'ingested', 'skipped', 'relocated' o 'failed'.

    `relocate` distingue dos situaciones que se parecen y no son lo mismo:

    - Escaneo o CLI: el mismo contenido en otra ruta significa que el fichero se
      ha MOVIDO (o que cambio DOCS_PATH). Se actualiza la ruta.
    - Subida: significa que alguien ha vuelto a subir algo que ya estaba. La
      copia nueva es redundante y quien llama la borra; reubicar el documento a
      esa copia seria justo lo contrario de lo que hace falta.
    """
    try:
        doc = loaders.load(path, doc_type=doc_type)
    except (loaders.UnsupportedFormat, loaders.EmptyDocument) as exc:
        log.warning("%s", exc)
        return "failed"
    except Exception as exc:
        # Un PDF corrupto hace estallar a pypdf con cualquier cosa (IndexError,
        # KeyError...). Visto en la carpeta real. Sin esto, un solo fichero malo
        # aborta el escaneo entero y los demas se quedan sin indexar.
        log.warning("%s: no se pudo leer (%s: %s)", path.name, type(exc).__name__, exc)
        return "failed"

    with conn.transaction():
        existing = conn.execute(
            "SELECT id, source_path FROM documents WHERE sha256 = %s", (doc.sha256,)
        ).fetchone()
        if existing:
            # Documentos indexados antes de existir la columna: se completa su
            # fecha al pasar por ellos, sin necesidad de reingerir.
            conn.execute(
                "UPDATE documents SET document_date = %s, "
                "meta = meta || jsonb_build_object('date_source', %s::text) "
                "WHERE id = %s AND document_date IS NULL",
                (doc.document_date, doc.meta.get("date_source"), existing["id"]),
            )
            if not force:
                if relocate and existing["source_path"] != doc.source_path:
                    # Mismo contenido en otra ruta: el fichero se ha movido (o
                    # se ha cambiado DOCS_PATH). Se actualiza la ruta en lugar
                    # de saltarlo: si no, "ver el original" seguiria apuntando
                    # al sitio viejo y se romperia al borrarlo.
                    conn.execute(
                        "UPDATE documents SET source_path = %s WHERE id = %s",
                        (doc.source_path, existing["id"]),
                    )
                    log.info(
                        "%s: mismo contenido que el documento %s, se actualiza la ruta",
                        path.name,
                        existing["id"],
                    )
                    return "relocated"
                log.info("%s: ya ingerido (id=%s), se salta", path.name, existing["id"])
                return "skipped"
            conn.execute("DELETE FROM documents WHERE id = %s", (existing["id"],))

        _mark_superseded(conn, doc)
        doc_id = insert_document(conn, doc)

    n_chunks = chunk_one(conn, doc_id) if chunk else 0
    # Commit explicito por documento: si la carpeta falla a mitad, lo ya
    # ingerido queda en la base, y cualquier otra conexion (el pool de la API)
    # lo ve de inmediato. No se delega en el cierre de la conexion.
    conn.commit()
    log.info(
        "%s: id=%s tipo=%s paginas=%s caracteres=%s fragmentos=%s",
        path.name,
        doc_id,
        doc.doc_type or "-",
        doc.page_count,
        doc.char_count,
        n_chunks if chunk else "-",
    )
    return "ingested"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ingesta documental de labrag")
    parser.add_argument(
        "target",
        nargs="?",
        default=str(config.DOCS_PATH),
        help="fichero o directorio a ingerir (por defecto DOCS_PATH)",
    )
    parser.add_argument(
        "--doc-type",
        help="fuerza el tipo; si se omite se deduce del subdirectorio",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="reingiere documentos cuyo hash ya esta en la base de datos",
    )
    parser.add_argument(
        "--no-chunk", action="store_true", help="ingiere sin trocear (FASE 2 aparte)"
    )
    parser.add_argument("--no-migrate", action="store_true", help="no migrar antes")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(levelname)-7s %(message)s", stream=sys.stderr
    )

    target = Path(args.target)
    if not target.exists():
        log.error("no existe: %s", target)
        return 2

    if not args.no_migrate:
        applied = db.migrate()
        if applied:
            log.info("migraciones aplicadas: %s", ", ".join(applied))

    files = discover(target)
    if not files:
        log.warning("no hay ficheros soportados en %s", target)
        return 0

    base = target if target.is_dir() else target.parent
    counts = {"ingested": 0, "skipped": 0, "failed": 0, "relocated": 0}
    with db.connect() as conn:
        for path in files:
            doc_type = args.doc_type or infer_doc_type(path, base)
            counts[
                ingest_file(conn, path, doc_type, args.force, chunk=not args.no_chunk)
            ] += 1

    log.info(
        "resumen: %s ingeridos, %s saltados, %s con la ruta actualizada, %s fallidos",
        counts["ingested"],
        counts["skipped"],
        counts["relocated"],
        counts["failed"],
    )
    return 1 if counts["failed"] and not counts["ingested"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
