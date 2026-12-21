"""Tests del escaneo de la carpeta de documentación."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fake_embedder import FakeEmbedder
from labrag import api, config, db, embeddings
from labrag.ingest import scan
from make_pdf import make_pdf


@pytest.fixture
def docs(tmp_path: Path, monkeypatch):
    raiz = tmp_path / "docs"
    (raiz / "convenio" / "2024").mkdir(parents=True)
    (raiz / "manual").mkdir()
    make_pdf(raiz / "convenio" / "2024" / "convenio.pdf",
             ["Articulo 34. Cambios de turno.\nAviso de 15 dias."])
    (raiz / "manual" / "alta.md").write_text(
        "3.2 Alta de usuario\nSe accede desde el panel.", encoding="utf-8")
    (raiz / "suelto.txt").write_text(
        "Articulo 1. Ambito.\nSe aplica a todo el personal.", encoding="utf-8")
    (raiz / "hoja.xlsx").write_bytes(b"no soportado")
    monkeypatch.setattr(config, "DOCS_PATH", raiz)
    return raiz


@pytest.fixture
def client(db_conn, docs, monkeypatch):
    monkeypatch.setattr(embeddings, "get_embedder", lambda *a, **k: FakeEmbedder())
    db.close_pool()
    with TestClient(api.app) as c:
        yield c
    db.close_pool()


def test_recorre_subcarpetas_y_deduce_el_tipo(client, docs):
    r = client.post("/scan")
    assert r.status_code == 202
    estado = client.get("/scan").json()
    assert estado["running"] is False, "TestClient espera a la tarea de fondo"
    assert estado["total"] == 3, "los 3 soportados; el .xlsx no se cuenta"
    assert estado["ingested"] == 3

    documentos = {d["title"]: d for d in client.get("/documents").json()["documents"]}
    assert documentos["convenio"]["doc_type"] == "convenio", "primer subdirectorio"
    assert documentos["alta"]["doc_type"] == "manual"
    assert documentos["suelto"]["doc_type"] is None, "en la raíz no hay tipo"


def test_lo_nuevo_queda_vectorizado(client):
    client.post("/scan")
    salud = client.get("/health").json()["embeddings"]
    assert salud["chunks"] > 0
    assert salud["pending"] == 0, "el escaneo deja el trabajo terminado"
    assert client.get("/scan").json()["vectorized"] > 0


def test_escanear_dos_veces_no_duplica(client, docs):
    client.post("/scan")
    primero = client.get("/documents").json()["documents"]
    client.post("/scan")
    estado = client.get("/scan").json()
    assert estado["ingested"] == 0
    assert estado["skipped"] == 3, "la ingesta ya descarta por sha256"
    assert len(client.get("/documents").json()["documents"]) == len(primero)


def test_incorpora_solo_lo_nuevo(client, docs):
    client.post("/scan")
    (docs / "convenio" / "nuevo.md").write_text(
        "Articulo 99. Teletrabajo.\nDos dias por semana.", encoding="utf-8")
    client.post("/scan")
    estado = client.get("/scan").json()
    assert estado["ingested"] == 1
    assert estado["skipped"] == 3
    assert [r["file"] for r in estado["results"]] == ["convenio/nuevo.md"]
    # y ya se puede consultar
    assert client.get("/search", params={"q": "teletrabajo"}).json()["chunks"]


def test_un_fichero_sin_texto_se_anota_como_fallido(client, docs):
    (docs / "vacio.md").write_text("   \n\n", encoding="utf-8")
    client.post("/scan")
    estado = client.get("/scan").json()
    assert estado["failed"] == 1
    fallidos = [r for r in estado["results"] if r["status"] == "failed"]
    assert fallidos and fallidos[0]["file"] == "vacio.md"


def test_una_carpeta_inexistente_se_reporta(client, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DOCS_PATH", tmp_path / "no-existe")
    client.post("/scan")
    estado = client.get("/scan").json()
    assert "karpetarik" in estado["error"]


def test_no_se_solapan_dos_escaneos(client, monkeypatch):
    """El segundo se descarta en lugar de duplicar trabajo."""
    monkeypatch.setitem(scan._estado, "running", True)
    r = client.post("/scan")
    assert r.status_code == 409
    assert "abian" in r.json()["detail"]


def test_el_estado_no_devuelve_una_linea_por_fichero_ya_indexado(client):
    """Una carpeta con cientos de ficheros ya indexados no debe inundar."""
    client.post("/scan")
    client.post("/scan")
    assert client.get("/scan").json()["results"] == []


def test_el_escaneo_no_sale_de_docs_path(client, docs):
    """No se toca nada de fuera de la carpeta configurada.

    Se añade como test tras una confusión mía: encontré un PDF corrupto con un
    script que recorría la carpeta PADRE y lo conté como si el escaneo lo
    hubiera visto. El escaneo nunca salió de DOCS_PATH; el test lo fija.
    """
    fuera = docs.parent / "de-fuera.md"
    fuera.write_text("Articulo 1. Esto no debe indexarse nunca.", encoding="utf-8")
    hermana = docs.parent / "otra-carpeta"
    hermana.mkdir()
    (hermana / "tampoco.md").write_text("Articulo 2. Ni esto.", encoding="utf-8")

    client.post("/scan")
    estado = client.get("/scan").json()
    assert estado["total"] == 3, "solo los 3 soportados de dentro de DOCS_PATH"

    rutas = [
        d["title"] for d in client.get("/documents").json()["documents"]
    ]
    assert "de-fuera" not in rutas
    assert "tampoco" not in rutas


def test_la_ruta_se_guarda_relativa_a_docs_path(client, docs, db_conn):
    """Host (/home/...) y contenedor (/app/docs) ven la misma carpeta con otra
    ruta: con rutas absolutas se reubicaban mutuamente en cada escaneo."""
    client.post("/scan")
    rutas = {r["source_path"] for r in db_conn.execute("SELECT source_path FROM documents")}
    assert rutas == {"convenio/2024/convenio.pdf", "manual/alta.md", "suelto.txt"}

    # La misma carpeta vista desde otra ruta: nada se reubica.
    otra = docs.parent / "montada"
    otra.symlink_to(docs)
    config.DOCS_PATH = otra
    client.post("/scan")
    estado = client.get("/scan").json()
    assert estado["relocated"] == 0 and estado["skipped"] == 3

    # Y el original se sigue sirviendo.
    doc_id = client.get("/documents").json()["documents"][0]["id"]
    assert client.get(f"/documents/{doc_id}/original").status_code == 200


def test_el_arbol_refleja_la_carpeta_entera(client, docs):
    """Muestra tambien lo no admitido y lo aun sin indexar, no solo la base."""
    client.post("/ingest", files={"files": ("nuevo.txt", b"Articulo 9. Texto suficiente.", "text/plain")})
    (docs / ".oculto").write_text("x")
    arbol = client.get("/documents/tree").json()
    por_ruta = {n["path"]: n for n in arbol["nodes"]}

    assert por_ruta["convenio"]["kind"] == "dir"
    assert por_ruta["convenio/2024"]["kind"] == "dir"
    assert por_ruta["hoja.xlsx"]["supported"] is False
    assert por_ruta["suelto.txt"]["doc"] is None, "admitido pero sin indexar"
    assert por_ruta["nuevo.txt"]["doc"]["chunks"] >= 1
    assert ".oculto" not in por_ruta

    (docs / "nuevo.txt").unlink()
    nodo = {n["path"]: n for n in client.get("/documents/tree").json()["nodes"]}["nuevo.txt"]
    assert nodo["on_disk"] is False and nodo["doc"], "indexado pero ya no en la carpeta"
