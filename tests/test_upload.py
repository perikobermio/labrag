"""Tests de subida de ficheros: saneado de nombres y endpoint /ingest."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from labrag import api, config, db
from labrag.ingest import upload
from make_pdf import make_pdf


@pytest.fixture
def docs_path(tmp_path: Path, monkeypatch):
    """Aisla DOCS_PATH: los tests no escriben en la carpeta real."""
    destino = tmp_path / "docs"
    destino.mkdir()
    monkeypatch.setattr(config, "DOCS_PATH", destino)
    return destino


@pytest.fixture
def client(db_conn, docs_path):
    db.close_pool()
    with TestClient(api.app) as c:
        yield c
    db.close_pool()


def pdf_bytes(tmp_path: Path, texto="Articulo 34. Turno.\nAviso 48 horas.") -> bytes:
    return make_pdf(tmp_path / "tmp.pdf", [texto]).read_bytes()


# --------------------------------------------------------------- saneado


@pytest.mark.parametrize(
    "entrada,esperado",
    [
        ("Convenio ETB 2024.pdf", "convenio-etb-2024.pdf"),
        ("acuerdo_jornada.PDF", "acuerdo_jornada.pdf"),
        ("../../../etc/passwd.md", "passwd.md"),
        ("/absoluto/manual.md", "manual.md"),
        ("añós raros ñ.md", "anos-raros-n.md"),
        (".oculto.md", "oculto.md"),  # deja de estar oculto, pero es valido
    ],
)
def test_nombres_saneados(entrada, esperado):
    assert upload.safe_name(entrada) == esperado


@pytest.mark.parametrize("malo", ["", "   ", "..", "/", "..."])
def test_nombres_rechazados(malo):
    with pytest.raises(upload.RejectedUpload):
        upload.safe_name(malo)


def test_doc_type_saneado():
    assert upload.safe_doc_type("Convenio ETB") == "convenio-etb"
    assert upload.safe_doc_type(None) is None
    # nunca puede introducir separadores de ruta
    for entrada in ("../otro", "a/b", "..\\c"):
        assert "/" not in upload.safe_doc_type(entrada)


def test_el_destino_nunca_sale_de_docs_path(docs_path):
    destino = upload.target_path("../../fuera.md", "convenio")
    assert docs_path in destino.parents


def test_extension_no_soportada(docs_path):
    with pytest.raises(upload.RejectedUpload, match="solo se aceptan"):
        upload.target_path("hoja.xlsx", None)


def test_limite_de_tamano(docs_path, monkeypatch):
    monkeypatch.setattr(config, "MAX_UPLOAD_MB", 1)
    with pytest.raises(upload.RejectedUpload, match="supera el limite"):
        upload.save(b"x" * (2 * 1024 * 1024), "grande.md", None)


def test_mismo_nombre_distinto_contenido_no_se_pisa(docs_path):
    primero = upload.save(b"Articulo 1. Uno.", "notas.md", "convenio")
    segundo = upload.save(b"Articulo 2. Dos.", "notas.md", "convenio")
    assert primero.name == "notas.md"
    assert segundo.name == "notas-2.md"
    assert primero.read_bytes() != segundo.read_bytes()


# --------------------------------------------------------------- endpoint


def test_subida_deja_el_documento_consultable(client, docs_path, tmp_path):
    r = client.post(
        "/ingest",
        files={"files": ("Convenio ETB.pdf", pdf_bytes(tmp_path), "application/pdf")},
        data={"doc_type": "convenio"},
    )
    assert r.status_code == 201
    assert r.json()["results"] == [
        {"file": "Convenio ETB.pdf", "status": "ingested", "stored_as": "convenio-etb.pdf"}
    ]
    # aterriza en DOCS_PATH/<doc_type>/
    assert (docs_path / "convenio" / "convenio-etb.pdf").is_file()
    # y ya se puede consultar
    chunks = client.get("/search", params={"q": "turno"}).json()["chunks"]
    assert chunks and "Articulo 34" in chunks[0]["heading_path"]


def test_subida_de_varios_ficheros(client, tmp_path):
    r = client.post(
        "/ingest",
        files=[
            ("files", ("a.md", b"Articulo 1. Ambito.\nSe aplica a todos.", "text/markdown")),
            ("files", ("b.xlsx", b"basura", "application/octet-stream")),
        ],
    )
    estados = {x["file"]: x["status"] for x in r.json()["results"]}
    assert estados == {"a.md": "ingested", "b.xlsx": "rejected"}
    assert client.get("/health").json()["documents"] == 1


def test_contenido_duplicado_se_descarta(client, docs_path, tmp_path):
    contenido = pdf_bytes(tmp_path)
    for _ in range(2):
        r = client.post("/ingest", files={"files": ("c.pdf", contenido, "application/pdf")})
    assert r.json()["results"][0]["status"] == "skipped"
    assert client.get("/health").json()["documents"] == 1
    # la copia redundante no se queda en disco
    assert sorted(p.name for p in docs_path.rglob("*.pdf")) == ["c.pdf"]


def test_fichero_sin_texto_no_deja_rastro(client, docs_path):
    r = client.post("/ingest", files={"files": ("vacio.md", b"   \n\n", "text/markdown")})
    assert r.json()["results"][0]["status"] == "failed"
    assert list(docs_path.rglob("*.md")) == []
    assert client.get("/health").json()["documents"] == 0


def test_health_publica_la_configuracion(client, docs_path):
    body = client.get("/health").json()
    assert body["docs_path"] == str(docs_path)
    assert ".pdf" in body["accepted"]
    assert body["max_upload_mb"] == config.MAX_UPLOAD_MB


def test_quitar_del_indice_conserva_el_fichero(client, docs_path, tmp_path):
    client.post(
        "/ingest",
        files={"files": ("d.pdf", pdf_bytes(tmp_path), "application/pdf")},
        data={"doc_type": "convenio"},
    )
    doc_id = client.get("/documents").json()["documents"][0]["id"]
    r = client.delete(f"/documents/{doc_id}")
    assert r.status_code == 200
    assert client.get("/health").json()["documents"] == 0
    assert Path(r.json()["file_kept_at"]).is_file()
    assert client.delete(f"/documents/{doc_id}").status_code == 404


def test_lo_subido_se_vectoriza_solo(client, docs_path, tmp_path, monkeypatch):
    """La subida deja el documento buscable TAMBIEN por significado.

    El troceado y la busqueda por texto quedan listos al responder; los
    vectores se generan en segundo plano.
    """
    import sys

    sys.path.insert(0, str(Path(__file__).parent))
    from fake_embedder import FakeEmbedder

    from labrag import embeddings

    monkeypatch.setattr(embeddings, "get_embedder", lambda *a, **k: FakeEmbedder())

    r = client.post(
        "/ingest",
        files={"files": ("guarderia.md", b"Articulo 99. Plus de guarderia.\n"
                                         b"El personal tendra derecho a 120 euros.",
                         "text/markdown")},
        data={"doc_type": "convenio"},
    )
    assert r.status_code == 201
    assert "pending_vectors" in r.json()

    # TestClient ejecuta las tareas de fondo antes de devolver el control
    salud = client.get("/health").json()["embeddings"]
    assert salud["pending"] == 0, "no debe quedar nada sin vector"
    assert salud["vectors"] == salud["chunks"]

    hits = client.get(
        "/search", params={"q": "guarderia", "retriever": "vector"}
    ).json()["chunks"]
    assert hits, "el documento recien subido debe encontrarse por vectores"


def test_sin_modelo_el_documento_queda_pendiente(client, docs_path, monkeypatch, caplog):
    """Sin modelo, la subida no falla: el documento queda pendiente de vector."""
    from labrag import embeddings

    def sin_modelo(*_a, **_k):
        raise embeddings.EmbedderUnavailable("sin modelo")

    monkeypatch.setattr(embeddings, "get_embedder", sin_modelo)
    with caplog.at_level("WARNING"):
        r = client.post(
            "/ingest",
            files={"files": ("x.md", b"Articulo 1. Ambito.\nSe aplica a todos.",
                             "text/markdown")},
        )
    assert r.status_code == 201
    assert client.get("/health").json()["embeddings"]["pending"] >= 1
    assert "no se pudieron vectorizar" in caplog.text
    # y sigue siendo consultable por texto
    assert client.get("/search", params={"q": "ambito"}).json()["chunks"]
