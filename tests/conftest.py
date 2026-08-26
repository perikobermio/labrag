import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import psycopg
import pytest

from labrag import config


def _test_url(url: str) -> str:
    """Deriva la URL de la base de datos de tests: <db>_test.

    Los tests NUNCA deben tocar la base con los documentos reales: borran
    tablas entre casos.
    """
    parts = urlsplit(url)
    name = parts.path.lstrip("/") or "labrag"
    if not name.endswith("_test"):
        name += "_test"
    return urlunsplit(parts._replace(path=f"/{name}"))


def _admin_url(url: str) -> str:
    return urlunsplit(urlsplit(url)._replace(path="/postgres"))


@pytest.fixture(scope="session", autouse=True)
def test_database():
    """Crea (si hace falta) y migra la base de datos de tests."""
    url = _test_url(config.DATABASE_URL)
    name = urlsplit(url).path.lstrip("/")
    try:
        with psycopg.connect(
            _admin_url(config.DATABASE_URL), autocommit=True, connect_timeout=3
        ) as adm:
            existe = adm.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (name,)
            ).fetchone()
            if not existe:
                adm.execute(f'CREATE DATABASE "{name}"')
    except psycopg.OperationalError as exc:
        pytest.skip(f"sin Postgres en {config.DATABASE_URL}: {exc}")

    config.DATABASE_URL = url  # a partir de aqui todo el codigo apunta al test
    from labrag import db

    db.migrate()
    yield url


@pytest.fixture(autouse=True)
def sin_modelo_real(monkeypatch):
    """La bateria nunca carga el modelo de embeddings de verdad.

    Cargarlo cuesta segundos y sale a la red (fastembed consulta el repositorio
    de Hugging Face), lo que colgaba la bateria detras del proxy corporativo.
    Los tests que necesitan vectores usan FakeEmbedder explicitamente.
    """
    from labrag import embeddings

    def prohibido(*_a, **_k):
        raise embeddings.EmbedderUnavailable(
            "los tests no cargan el modelo real: usa FakeEmbedder"
        )

    monkeypatch.setattr(embeddings, "get_embedder", prohibido)
    embeddings._cache.clear()


@pytest.fixture
def db_conn(test_database):
    """Conexion limpia: las tablas se vacian antes de cada test."""
    from labrag import db

    with db.connect() as conn:
        with conn.transaction():
            # answer_cache no depende de documents: hay que vaciarla aparte o
            # las respuestas de un test se cuelan en el siguiente.
            conn.execute("TRUNCATE documents, answer_cache CASCADE")
        yield conn
