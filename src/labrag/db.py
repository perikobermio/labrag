"""Acceso a Postgres y aplicacion de migraciones.

Las migraciones son ficheros `sql/NNN_*.sql` aplicados en orden y registrados
en `schema_migrations`, de modo que arrancar dos veces es inofensivo.
"""
from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from . import config

log = logging.getLogger(__name__)


_pool: ConnectionPool | None = None


def pool() -> ConnectionPool:
    """Pool para la API. Se abre a la primera peticion y se reutiliza."""
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            config.DATABASE_URL,
            min_size=1,
            max_size=8,
            kwargs={"row_factory": dict_row},
            open=True,
        )
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def connect(autocommit: bool = False) -> Iterator[psycopg.Connection]:
    with psycopg.connect(
        config.DATABASE_URL, row_factory=dict_row, autocommit=autocommit
    ) as conn:
        yield conn


def migrate() -> list[str]:
    """Aplica las migraciones pendientes. Devuelve las aplicadas ahora."""
    files = sorted(config.SQL_DIR.glob("*.sql"))
    if not files:
        raise RuntimeError(f"no hay migraciones en {config.SQL_DIR}")

    applied: list[str] = []
    with connect(autocommit=True) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
              filename   text PRIMARY KEY,
              applied_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        done = {
            r["filename"]
            for r in conn.execute("SELECT filename FROM schema_migrations")
        }
        for path in files:
            if path.name in done:
                continue
            log.info("aplicando migracion %s", path.name)
            # Cada migracion en su propia transaccion: si falla una, las
            # anteriores quedan aplicadas y registradas.
            with conn.transaction():
                conn.execute(path.read_text(encoding="utf-8"))
                conn.execute(
                    "INSERT INTO schema_migrations (filename) VALUES (%s)",
                    (path.name,),
                )
            applied.append(path.name)
    return applied
