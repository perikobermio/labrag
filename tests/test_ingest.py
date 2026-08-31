"""Tests de ingesta contra Postgres. Se saltan si no hay base de datos."""
from pathlib import Path

from labrag.ingest import pipeline
from make_pdf import make_pdf


def _n_documentos(conn, path) -> int:
    return conn.execute(
        "SELECT count(*) AS n FROM documents WHERE source_path = %s", (str(path),)
    ).fetchone()["n"]


def test_ingesta_es_idempotente(db_conn, tmp_path: Path):
    pdf = make_pdf(tmp_path / "convenio.pdf", ["Articulo 34.\nAviso 48 horas."])

    assert pipeline.ingest_file(db_conn, pdf, "convenio", force=False) == "ingested"
    assert pipeline.ingest_file(db_conn, pdf, "convenio", force=False) == "skipped"

    assert _n_documentos(db_conn, pdf) == 1

    pages = db_conn.execute(
        "SELECT p.page_no, p.content FROM document_pages p "
        "JOIN documents d ON d.id = p.document_id WHERE d.source_path = %s "
        "ORDER BY p.page_no",
        (str(pdf),),
    ).fetchall()
    assert len(pages) == 1
    assert "Articulo 34" in pages[0]["content"]


def test_contenido_nuevo_supersede_al_anterior(db_conn, tmp_path: Path):
    path = tmp_path / "convenio_v.pdf"

    make_pdf(path, ["Version uno."])
    pipeline.ingest_file(db_conn, path, "convenio", force=False)
    make_pdf(path, ["Version dos, con cambios."])
    assert pipeline.ingest_file(db_conn, path, "convenio", force=False) == "ingested"

    rows = db_conn.execute(
        "SELECT meta ? 'superseded' AS old FROM documents WHERE source_path = %s "
        "ORDER BY id",
        (str(path),),
    ).fetchall()
    assert [r["old"] for r in rows] == [True, False]


def test_force_reingiere_sin_duplicar(db_conn, tmp_path: Path):
    pdf = make_pdf(tmp_path / "manual.pdf", ["Procedimiento 1."])

    pipeline.ingest_file(db_conn, pdf, "manual", force=False)
    assert pipeline.ingest_file(db_conn, pdf, "manual", force=True) == "ingested"
    assert _n_documentos(db_conn, pdf) == 1


def test_la_ingesta_deja_fragmentos_listos(db_conn, tmp_path: Path):
    """La FASE 2 se ejecuta como parte de la ingesta."""
    pdf = make_pdf(
        tmp_path / "convenio_chunks.pdf",
        [
            "Articulo 40. Jornada.\n1. La jornada anual sera de 1.700 horas.",
            "Articulo 41. Descansos.\nEntre jornadas mediaran 12 horas de descanso.",
        ],
    )
    assert pipeline.ingest_file(db_conn, pdf, "convenio", force=False) == "ingested"

    rows = db_conn.execute(
        "SELECT c.ord, c.heading_path, c.page_from, c.token_count "
        "FROM chunks c JOIN documents d ON d.id = c.document_id "
        "WHERE d.source_path = %s ORDER BY c.ord",
        (str(pdf),),
    ).fetchall()
    assert len(rows) == 2
    assert [r["ord"] for r in rows] == [0, 1]
    assert rows[0]["heading_path"] == "Articulo 40. Jornada"
    assert rows[1]["page_from"] == 2
    assert all(r["token_count"] > 0 for r in rows)


def test_reingesta_no_duplica_fragmentos(db_conn, tmp_path: Path):
    pdf = make_pdf(
        tmp_path / "manual_re.pdf",
        ["3.2 Alta de usuario", "Se accede desde el panel."],
    )
    pipeline.ingest_file(db_conn, pdf, "manual", force=False)
    pipeline.ingest_file(db_conn, pdf, "manual", force=True)
    row = db_conn.execute(
        "SELECT count(*) AS n FROM chunks c JOIN documents d ON d.id = c.document_id "
        "WHERE d.source_path = %s",
        (str(pdf),),
    ).fetchone()
    assert row["n"] == 1


def test_el_mismo_fichero_en_otra_ruta_actualiza_la_ruta(db_conn, tmp_path: Path):
    """Al cambiar DOCS_PATH o mover un fichero, "ver el original" no debe romperse."""
    viejo = tmp_path / "vieja" / "convenio.pdf"
    nuevo = tmp_path / "nueva" / "convenio.pdf"
    viejo.parent.mkdir()
    nuevo.parent.mkdir()
    make_pdf(viejo, ["Articulo 34. Turnos.\nAviso de 15 dias."])
    nuevo.write_bytes(viejo.read_bytes())  # mismo contenido, otra ruta

    assert pipeline.ingest_file(db_conn, viejo, "convenio", force=False) == "ingested"
    assert pipeline.ingest_file(db_conn, nuevo, "convenio", force=False) == "relocated"

    filas = db_conn.execute(
        "SELECT source_path FROM documents WHERE sha256 IS NOT NULL"
    ).fetchall()
    assert len(filas) == 1, "no se duplica el documento"
    assert filas[0]["source_path"] == str(nuevo)


def test_la_misma_ruta_dos_veces_sigue_siendo_skipped(db_conn, tmp_path: Path):
    pdf = make_pdf(tmp_path / "x.pdf", ["Articulo 1. Ambito.\nSe aplica a todos."])
    pipeline.ingest_file(db_conn, pdf, None, force=False)
    assert pipeline.ingest_file(db_conn, pdf, None, force=False) == "skipped"


def test_un_pdf_corrupto_no_aborta_la_tanda(db_conn, tmp_path: Path):
    """Visto en la carpeta real: un PDF hacía estallar a pypdf con IndexError.

    Sin esto, un solo fichero malo dejaba sin indexar a todos los demás.
    """
    roto = tmp_path / "roto.pdf"
    roto.write_bytes(b"%PDF-1.4\n" + b"basura que no es un PDF\n" * 20)
    bueno = make_pdf(tmp_path / "bueno.pdf", ["Articulo 1. Ambito.\nSe aplica a todos."])

    assert pipeline.ingest_file(db_conn, roto, None, force=False) == "failed"
    assert pipeline.ingest_file(db_conn, bueno, None, force=False) == "ingested"
