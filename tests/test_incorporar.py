"""Tests de la incorporacion desde la web: union, destino, nombre y fechas."""
from __future__ import annotations

import io
from pathlib import Path

import docx
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from esperar_trabajo import ClienteQueEspera
from labrag import api, config, db
from labrag.ingest import incorporar
from labrag.ingest.upload import RejectedUpload
from make_pdf import make_pdf


@pytest.fixture
def docs(tmp_path: Path, monkeypatch):
    raiz = tmp_path / "docs"
    (raiz / "Aktak").mkdir(parents=True)
    monkeypatch.setattr(config, "DOCS_PATH", raiz)
    return raiz


@pytest.fixture
def client(db_conn, docs):
    db.close_pool()
    with TestClient(api.app) as c:
        yield ClienteQueEspera(c)
    db.close_pool()


def pdf(tmp_path: Path, nombre: str, texto: str) -> tuple:
    ruta = make_pdf(tmp_path / nombre, [texto])
    return ("files", (nombre, ruta.read_bytes(), "application/pdf"))


def docx_bytes(*parrafos: str) -> bytes:
    d = docx.Document()
    for p in parrafos:
        d.add_paragraph(p)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------- endpoint


def test_une_varios_pdf_en_uno_con_el_nombre_elegido(client, docs, tmp_path, db_conn):
    r = client.post(
        "/incorporate",
        files=[
            pdf(tmp_path, "a.pdf", "Bilbao, 17 de junio de 2025\nArticulo 1. Primera parte del acta."),
            pdf(tmp_path, "b.pdf", "Articulo 2. Segunda parte con los acuerdos tomados."),
        ],
        # Aunque se mande una fecha, se ignora: sale del propio documento.
        data={"folder": "Aktak", "name": "Acta reunión 17 junio", "document_date": "2001-01-01"},
    )
    assert r.status_code == 201, r.text
    cuerpo = r.json()
    assert cuerpo["status"] == "ingested"
    assert cuerpo["path"] == "Aktak/Acta reunión 17 junio.pdf"

    final = docs / "Aktak" / "Acta reunión 17 junio.pdf"
    assert len(PdfReader(str(final)).pages) == 2, "las dos partes, en un solo PDF"

    fila = db_conn.execute(
        "SELECT title, doc_type, document_date, ingested_at, page_count, "
        "meta->>'date_source' AS origen FROM documents WHERE source_path = %s", (cuerpo["path"],)
    ).fetchone()
    assert fila["title"] == "Acta reunión 17 junio"
    assert fila["doc_type"] == "aktak", "el tipo sale de la carpeta, como al escanear"
    assert str(fila["document_date"]) == "2025-06-17", "la escrita en el texto"
    assert fila["origen"] == "texto"
    assert fila["ingested_at"] is not None
    assert fila["page_count"] == 2


def test_une_docx(client, docs):
    r = client.post(
        "/incorporate",
        files=[
            ("files", ("uno.docx", docx_bytes("Articulo 1. Texto de la primera parte."), "application/octet-stream")),
            ("files", ("dos.docx", docx_bytes("Articulo 2. Texto de la segunda parte."), "application/octet-stream")),
        ],
        data={"folder": "", "name": "Unido"},
    )
    assert r.status_code == 201, r.text
    texto = "\n".join(p.text for p in docx.Document(str(docs / "Unido.docx")).paragraphs)
    assert "primera parte" in texto and "segunda parte" in texto
    assert texto.index("primera") < texto.index("segunda"), "se respeta el orden"


def test_sin_fecha_en_el_texto_usa_la_del_nombre(client, docs, tmp_path, db_conn):
    r = client.post(
        "/incorporate",
        files=[pdf(tmp_path, "a.pdf", "Articulo 5. Un documento cualquiera con texto.")],
        data={"folder": "Aktak", "name": "2024.03.05 Acta"},
    )
    assert r.status_code == 201, r.text
    fila = db_conn.execute(
        "SELECT document_date, meta->>'date_source' AS origen FROM documents"
    ).fetchone()
    assert str(fila["document_date"]) == "2024-03-05"
    assert fila["origen"] == "nombre"


def test_sin_texto_ni_nombre_queda_sin_fecha(client, docs, tmp_path, db_conn):
    r = client.post(
        "/incorporate",
        files=[pdf(tmp_path, "a.pdf", "Articulo 5. Un documento cualquiera con texto.")],
        data={"folder": "Aktak", "name": "Sin fecha"},
    )
    assert r.status_code == 201, r.text
    fila = db_conn.execute(
        "SELECT document_date, meta->>'date_source' AS origen FROM documents"
    ).fetchone()
    # La fecha de creacion del PDF / de la subida NO es la del documento.
    assert fila["document_date"] is None
    assert fila["origen"] is None


@pytest.mark.parametrize(
    "datos,esperado",
    [
        ({"folder": "NoExiste", "name": "x"}, "karpetarik"),
        ({"folder": "../..", "name": "x"}, "kanpo dago"),
        ({"folder": "", "name": "  ..  "}, "hutsik"),
    ],
)
def test_destino_y_nombre_se_validan(client, tmp_path, datos, esperado):
    r = client.post(
        "/incorporate",
        files=[pdf(tmp_path, "a.pdf", "Articulo 1. Texto suficiente para indexar.")],
        data=datos,
    )
    assert r.status_code == 422
    assert esperado in r.json()["detail"]


def test_no_mezcla_tipos(client, tmp_path):
    r = client.post(
        "/incorporate",
        files=[
            pdf(tmp_path, "a.pdf", "Articulo 1. Texto."),
            ("files", ("b.docx", docx_bytes("Texto"), "application/octet-stream")),
        ],
        data={"folder": "", "name": "Mezcla"},
    )
    assert r.status_code == 422
    assert "mota desberdinetako" in r.json()["detail"]


def test_no_pisa_un_fichero_existente(client, docs, tmp_path):
    (docs / "Aktak" / "Acta.pdf").write_bytes(b"lo que ya habia")
    r = client.post(
        "/incorporate",
        files=[pdf(tmp_path, "a.pdf", "Articulo 1. Texto nuevo.")],
        data={"folder": "Aktak", "name": "Acta"},
    )
    assert r.status_code == 422
    assert "beste izen bat" in r.json()["detail"]
    assert (docs / "Aktak" / "Acta.pdf").read_bytes() == b"lo que ya habia"


def test_limite_de_tamano_del_resultado(client, tmp_path, monkeypatch, docs):
    monkeypatch.setattr(config, "MAX_UPLOAD_MB", 0)
    r = client.post(
        "/incorporate",
        files=[pdf(tmp_path, "a.pdf", "Articulo 1. Texto.")],
        data={"folder": "", "name": "Grande"},
    )
    assert r.status_code == 413
    assert not list(docs.glob("*.pdf")), "no queda nada a medias en la carpeta"


def test_contenido_repetido_no_duplica(client, docs, tmp_path):
    parte = pdf(tmp_path, "a.pdf", "Articulo 1. Mismo contenido exacto en los dos.")
    assert client.post("/incorporate", files=[parte], data={"name": "Primero"}).status_code == 201
    r = client.post("/incorporate", files=[parte], data={"name": "Segundo"})
    assert r.json()["status"] == "skipped"
    assert "Primero.pdf" in r.json()["detail"]
    assert not (docs / "Segundo.pdf").exists()


# ------------------------------------------------------------- unidades


@pytest.mark.parametrize(
    "entrada,esperado",
    [
        ("Acta reunión 17/06", "Acta reunión 17 06"),
        ("  ../../etc/passwd ", "etc passwd"),
        ('a:b*c?"d<e>f|g', "a b c d e f g"),
    ],
)
def test_nombre_limpio_respeta_acentos_y_espacios(entrada, esperado):
    assert incorporar.nombre_limpio(entrada) == esperado


def test_texto_se_une_con_encabezados(docs, tmp_path):
    a = tmp_path / "uno.txt"
    b = tmp_path / "dos.md"
    a.write_text("Primero")
    b.write_text("Segundo")
    final = incorporar.componer(
        [incorporar.Parte("uno.txt", a), incorporar.Parte("dos.md", b)], "Notas", ""
    )
    assert final.name == "Notas.md"
    assert final.read_text() == "# uno\n\nPrimero\n\n# dos\n\nSegundo\n"


def test_extension_no_admitida():
    with pytest.raises(RejectedUpload, match="bakarrik onartzen"):
        incorporar.familia([incorporar.Parte("hoja.xlsx", Path("x"))])


# ------------------------------------------------------------- editar fecha


def test_se_puede_corregir_y_quitar_la_fecha(client, tmp_path, db_conn):
    r = client.post(
        "/incorporate",
        files=[pdf(tmp_path, "a.pdf", "Articulo 1. Acta con fecha mal puesta.")],
        data={"name": "Acta"},
    )
    doc_id = r.json()["document"]["id"]

    r = client.patch(f"/documents/{doc_id}", json={"document_date": "2025-06-17"})
    assert r.status_code == 200
    assert r.json()["document_date"] == "2025-06-17"
    assert r.json()["date_source"] == "manual"
    arbol = client.get("/documents/tree").json()["nodes"]
    assert [n for n in arbol if n.get("doc")][0]["doc"]["document_date"] == "2025-06-17"

    r = client.patch(f"/documents/{doc_id}", json={"document_date": None})
    assert r.status_code == 200 and r.json()["document_date"] is None


def test_editar_fecha_valida(client):
    assert client.patch("/documents/999999", json={"document_date": "2025-01-01"}).status_code == 404
    assert client.patch("/documents/1", json={"document_date": "no-es-fecha"}).status_code == 422
    assert client.patch("/documents/1", json={}).status_code == 422, "hay que decir la fecha"


# ------------------------------------------------------ segundo plano


def test_incorporar_responde_al_momento_y_se_consulta_el_trabajo(client, docs, tmp_path):
    """Visto en produccion: con el OCR dentro de la peticion, un proxy corto la
    conexion al minuto. Ahora la peticion solo sube: responde 202 con un id."""
    crudo = client._client  # sin esperar
    r = crudo.post(
        "/incorporate",
        files=[pdf(tmp_path, "a.pdf", "Bilbao, 17 de junio de 2025\nArticulo 1. Texto del acta.")],
        data={"folder": "Aktak", "name": "En segundo plano"},
    )
    assert r.status_code == 202
    cuerpo = r.json()
    assert cuerpo["status"] == "running" and cuerpo["poll"] == f"jobs/{cuerpo['job']}"

    from esperar_trabajo import esperar

    final = esperar(crudo, r)
    assert final.status_code == 201
    assert final.json()["path"] == "Aktak/En segundo plano.pdf"
    estado = crudo.get(f"/jobs/{cuerpo['job']}").json()
    assert estado["status"] == "done" and estado["kind"] == "incorporar"
    assert estado["result"]["document"]["page_count"] == 1


def test_lo_que_se_puede_validar_falla_sin_lanzar_trabajo(client, docs, tmp_path):
    crudo = client._client
    (docs / "Aktak" / "Ya.pdf").write_bytes(b"%PDF")
    for datos, texto in [
        ({"folder": "NoExiste", "name": "X"}, "karpetarik"),
        ({"folder": "Aktak", "name": "Ya"}, "badago"),
        ({"folder": "", "name": "   "}, "hutsik"),
    ]:
        r = crudo.post("/incorporate", files=[pdf(tmp_path, "a.pdf", "Texto")], data=datos)
        assert r.status_code == 422, (datos, r.text)
        assert texto in r.json()["detail"]


def test_un_fallo_dentro_del_trabajo_llega_con_su_codigo(client, docs, tmp_path):
    roto = ("files", ("roto.pdf", b"%PDF-1.4 esto no es un pdf", "application/pdf"))
    r = client.post("/incorporate", files=[roto, pdf(tmp_path, "b.pdf", "Texto")],
                    data={"folder": "", "name": "Roto"})
    assert r.status_code == 422
    assert "ezin izan dira fitxategiak batu" in r.json()["detail"]
    assert not (docs / "Roto.pdf").exists()


def test_trabajo_desconocido(client):
    r = client.get("/jobs/noexiste")
    assert r.status_code == 404
