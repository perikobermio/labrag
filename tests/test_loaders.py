from pathlib import Path

import pytest

from labrag.ingest import loaders
from make_pdf import make_pdf


def test_pdf_una_pagina_por_pagina(tmp_path: Path):
    pdf = make_pdf(tmp_path / "convenio.pdf", ["Articulo 34.\nAviso 48 horas.", "Articulo 35."])
    doc = loaders.load(pdf, doc_type="convenio")
    assert doc.page_count == 2
    assert doc.pages[0].page_no == 1
    assert "Articulo 34" in doc.pages[0].content
    assert doc.meta["paginated"] is True
    assert len(doc.sha256) == 64


def test_titulo_desde_nombre_de_fichero(tmp_path: Path):
    f = tmp_path / "convenio_etb_2024.md"
    f.write_text("Articulo 1. Ambito.\n", encoding="utf-8")
    assert loaders.load(f).title == "convenio etb 2024"


def test_markdown_sin_paginacion(tmp_path: Path):
    f = tmp_path / "notas.md"
    f.write_text("Articulo 12.\n\n\n\nVacaciones: 23 dias.\n", encoding="utf-8")
    doc = loaders.load(f)
    assert doc.page_count == 1
    assert doc.meta["paginated"] is False
    # el limpiador colapsa los saltos multiples pero conserva el parrafo
    assert doc.pages[0].content == "Articulo 12.\n\nVacaciones: 23 dias."


def test_hash_estable_e_independiente_del_nombre(tmp_path: Path):
    a, b = tmp_path / "a.md", tmp_path / "b.md"
    a.write_text("mismo contenido", encoding="utf-8")
    b.write_text("mismo contenido", encoding="utf-8")
    assert loaders.load(a).sha256 == loaders.load(b).sha256


def test_formato_no_soportado(tmp_path: Path):
    f = tmp_path / "hoja.xlsx"
    f.write_bytes(b"x")
    with pytest.raises(loaders.UnsupportedFormat):
        loaders.load(f)


def test_documento_vacio(tmp_path: Path):
    f = tmp_path / "vacio.txt"
    f.write_text("   \n\n", encoding="utf-8")
    with pytest.raises(loaders.EmptyDocument):
        loaders.load(f)


def test_el_titulo_incrustado_en_el_pdf_no_manda(tmp_path: Path):
    """Caso real: un PDF del protocolo de acoso decía dentro "Calendario de
    trabajo", y la cita mostraba un documento equivocado."""
    from make_pdf import make_pdf

    pdf = make_pdf(tmp_path / "protocolo acoso laboral.pdf", ["Articulo 1. Ambito."])
    # se le incrusta un titulo enganioso
    datos = pdf.read_bytes().replace(
        b"trailer<<", b"trailer<</Info<</Title(ANEXO III: Calendario)>>", 1
    )
    pdf.write_bytes(datos)

    doc = loaders.load(pdf)
    assert doc.title == "protocolo acoso laboral", "manda el nombre del fichero"
