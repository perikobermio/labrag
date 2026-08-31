"""Tests de la API. Usa la base de datos de tests via el pool."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from labrag import api, db
from labrag.ingest import pipeline


@pytest.fixture
def client(db_conn, tmp_path: Path):
    from make_pdf import make_pdf

    pipeline.ingest_file(
        db_conn,
        make_pdf(
            tmp_path / "convenio.pdf",
            [
                "Articulo 34. Cambios de turno.\n"
                "Los cambios deberan comunicarse con 48 horas de antelacion.",
                "Articulo 35. Permisos.\nPermiso retribuido por matrimonio.",
            ],
        ),
        "convenio",
        force=False,
    )
    db.close_pool()  # el pool debe abrirse contra la base de tests
    with TestClient(api.app) as c:
        yield c
    db.close_pool()


def test_health(client):
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["documents"] == 1
    assert body["chunks"] == 2
    assert {"lexical", "vector", "hybrid"} <= set(body["retrievers"])


def test_search_forma_de_la_respuesta(client):
    body = client.get("/search", params={"q": "cambio de turno"}).json()
    assert body["query"] == "cambio de turno"
    assert body["retriever"] == api.DEFAULT_RETRIEVER
    assert body["answer"] is None, "sin LLM hasta la FASE 7"
    assert body["chunks"]
    chunk = body["chunks"][0]
    for campo in (
        "chunk_id", "document_id", "title", "heading_path", "page_from",
        "content", "snippet", "score", "matched_by", "citation",
    ):
        assert campo in chunk


def test_se_puede_forzar_el_recuperador(client):
    """Es como se comparan los recuperadores sobre las mismas preguntas."""
    for nombre in ("lexical", "hybrid"):
        body = client.get("/search", params={"q": "turno", "retriever": nombre}).json()
        assert body["retriever"] == nombre


def test_vectorial_sin_modelo_da_503_explicito(client, monkeypatch):
    """Sin modelo de embeddings, el recuperador vectorial no tiene alternativa."""
    from labrag import embeddings

    def sin_modelo():
        raise embeddings.EmbedderUnavailable("falta sentence-transformers")

    monkeypatch.setattr(embeddings, "get_embedder", sin_modelo)
    r = client.get("/search", params={"q": "turno", "retriever": "vector"})
    assert r.status_code == 503
    assert "sentence-transformers" in r.json()["detail"]


def test_hibrida_degrada_a_lexica_sin_modelo(client, monkeypatch):
    """La hibrida sí tiene alternativa: sigue respondiendo."""
    from labrag import embeddings

    monkeypatch.setattr(
        embeddings,
        "get_embedder",
        lambda: (_ for _ in ()).throw(embeddings.EmbedderUnavailable("sin modelo")),
    )
    body = client.get("/search", params={"q": "turno", "retriever": "hybrid"}).json()
    assert body["chunks"], "debe devolver los resultados léxicos"


def test_health_informa_del_estado_de_los_vectores(client):
    emb = client.get("/health").json()["embeddings"]
    assert emb["dim"] == 384
    assert emb["chunks"] >= 1
    assert emb["enabled"] is (emb["vectors"] > 0)


def test_search_sin_resultados_devuelve_lista_vacia(client):
    body = client.get("/search", params={"q": "zorionak zuri"}).json()
    assert body["chunks"] == []


def test_search_exige_consulta(client):
    assert client.get("/search").status_code == 422
    assert client.get("/search", params={"q": ""}).status_code == 422


def test_search_retriever_desconocido(client):
    r = client.get("/search", params={"q": "turno", "retriever": "magico"})
    assert r.status_code == 400
    assert "magico" in r.json()["detail"]


def test_search_k_acotado(client):
    assert client.get("/search", params={"q": "turno", "k": 0}).status_code == 422
    assert client.get("/search", params={"q": "turno", "k": 999}).status_code == 422


def test_listado_de_documentos(client):
    docs = client.get("/documents").json()["documents"]
    assert len(docs) == 1
    assert docs[0]["chunks"] == 2
    assert docs[0]["superseded"] is False


def test_documento_y_pagina(client):
    doc_id = client.get("/documents").json()["documents"][0]["id"]
    body = client.get(f"/documents/{doc_id}", params={"page": 2}).json()
    assert "Articulo 35" in body["page"]["content"]
    assert client.get(f"/documents/{doc_id}", params={"page": 99}).status_code == 404
    assert client.get("/documents/999999").status_code == 404


def test_original_descargable(client):
    doc_id = client.get("/documents").json()["documents"][0]["id"]
    r = client.get(f"/documents/{doc_id}/original")
    assert r.status_code == 200
    assert r.content.startswith(b"%PDF")


def test_frontend_servido_en_la_raiz(client):
    """El build de Vue se monta en / sin tapar los endpoints de la API."""
    if not api.STATIC_DIR.is_dir():
        pytest.skip("frontend sin construir (make front-build)")
    home = client.get("/")
    assert home.status_code == 200
    assert "text/html" in home.headers["content-type"]
    assert "<div id=\"app\">" in home.text
    # y la API sigue respondiendo bajo el mismo prefijo
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/search", params={"q": "turno"}).json()["retriever"]


def test_los_documentos_traen_su_ruta_relativa(client, tmp_path, monkeypatch):
    """La interfaz los muestra en árbol: necesita la ruta dentro de DOCS_PATH."""
    from labrag import config

    monkeypatch.setattr(config, "DOCS_PATH", tmp_path)
    body = client.get("/documents").json()
    assert body["root"] == str(tmp_path)
    doc = body["documents"][0]
    assert "path" in doc
    assert "source_path" not in doc, "la ruta absoluta no sale a la interfaz"


def test_un_documento_de_fuera_de_docs_path_no_rompe(client, monkeypatch, tmp_path):
    from labrag import config

    monkeypatch.setattr(config, "DOCS_PATH", tmp_path / "otra")
    doc = client.get("/documents").json()["documents"][0]
    assert "/" not in doc["path"], "fuera de DOCS_PATH: solo el nombre"
