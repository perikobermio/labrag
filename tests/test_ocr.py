"""Tests de OCR. Se saltan si el sistema no puede hacer OCR."""
from __future__ import annotations

from pathlib import Path

import pytest

from labrag import config, ocr
from labrag.ingest import loaders

TEXTO = [
    "Articulo 34. Cambios de turno.",
    "El cambio de turno se notificara con 15 dias",
    "de antelacion a las personas afectadas.",
]


def pdf_escaneado(destino: Path, lineas=TEXTO) -> Path:
    """PDF que es SOLO imagen: ni una letra de texto real."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("L", (1240, 220 + 60 * len(lineas)), 255)
    dibujo = ImageDraw.Draw(img)
    try:
        fuente = ImageFont.truetype(
            "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf", 34
        )
    except OSError:  # pragma: no cover
        fuente = ImageFont.load_default()
    for i, linea in enumerate(lineas):
        dibujo.text((60, 60 + i * 60), linea, fill=0, font=fuente)
    img.save(destino, "PDF", resolution=150)
    return destino


@pytest.fixture(autouse=True)
def ocr_usable():
    estado = ocr.comprobar()
    if not estado["usable"]:
        pytest.skip(f"OCR no usable en esta maquina: {estado}")


def test_un_pdf_imagen_no_da_texto_sin_ocr(tmp_path: Path, monkeypatch):
    """La linea base: sin OCR ese PDF es ilegible para el sistema."""
    monkeypatch.setattr(config, "OCR_ENABLED", False)
    pdf = pdf_escaneado(tmp_path / "escaneado.pdf")
    with pytest.raises(loaders.EmptyDocument):
        loaders.load(pdf)


def test_el_ocr_recupera_el_texto(tmp_path: Path):
    doc = loaders.load(pdf_escaneado(tmp_path / "escaneado.pdf"))
    texto = " ".join(doc.pages[0].content.split())
    assert "Cambios de turno" in texto
    assert "15 dias" in texto
    assert doc.meta["ocr"] is True
    assert doc.meta["ocr_gain_chars"] > 100


def test_conserva_la_correspondencia_de_paginas(tmp_path: Path):
    """El numero de pagina de una cita depende de esto."""
    from PIL import Image, ImageDraw

    paginas = []
    for n in (1, 2):
        img = Image.new("L", (1000, 300), 255)
        ImageDraw.Draw(img).text((60, 120), f"Pagina numero {n} del anexo", fill=0)
        paginas.append(img)
    pdf = tmp_path / "dos.pdf"
    paginas[0].save(pdf, "PDF", resolution=150, save_all=True,
                    append_images=paginas[1:])

    doc = loaders.load(pdf)
    assert doc.meta["pdf_pages_total"] == 2
    assert [p.page_no for p in doc.pages] == [1, 2]


def test_un_pdf_con_texto_no_se_ocriza(tmp_path: Path):
    """`--skip-text` y el umbral: no se toca lo que ya es bueno."""
    from make_pdf import make_pdf

    pdf = make_pdf(tmp_path / "digital.pdf", ["Articulo 8. " + "Vacaciones. " * 30])
    doc = loaders.load(pdf)
    assert "ocr" not in doc.meta, "no hacia falta OCR"


def test_si_el_ocr_falla_se_conserva_lo_que_haya(tmp_path: Path, monkeypatch):
    """Un OCR roto no debe hacer que el documento entero se pierda."""
    from make_pdf import make_pdf

    def revienta(_):
        raise ocr.OcrNoDisponible("tesseract no responde")

    monkeypatch.setattr(ocr, "ocr_pdf", revienta)
    monkeypatch.setattr(loaders.ocr, "ocr_pdf", revienta)
    # PDF con poco texto: entra en la rama de OCR
    pdf = make_pdf(tmp_path / "pobre.pdf", ["Articulo 1."])
    doc = loaders.load(pdf)
    assert doc.pages, "se indexa lo poco que tenga"
    assert doc.meta["suspect_scanned"] is True
    assert "tesseract no responde" in doc.meta["ocr_error"]


def test_health_informa_del_estado_del_ocr():
    estado = ocr.comprobar()
    assert estado["langs"] == config.OCR_LANGS
    assert estado["missing_langs"] == []


def test_un_documento_corto_pero_digital_no_dispara_ocr(tmp_path: Path):
    """Un memorándum de dos frases tiene capa de texto: no es un escaneo.

    La primera versión medía caracteres por página y le aplicaba OCR: minutos
    de trabajo para no ganar nada.
    """
    from make_pdf import make_pdf

    pdf = make_pdf(tmp_path / "memo.pdf", ["Se convoca reunion el jueves a las 10."])
    doc = loaders.load(pdf)
    assert "ocr" not in doc.meta
    assert "ocr_error" not in doc.meta


def test_un_mixto_si_dispara_ocr(tmp_path: Path):
    """Portada digital + tres anexos escaneados: hay que ocrizar."""
    from PIL import Image, ImageDraw

    paginas = []
    portada = Image.new("L", (1000, 300), 255)
    ImageDraw.Draw(portada).text((60, 120), "Indice del expediente completo", fill=0)
    paginas.append(portada)
    for n in range(3):
        img = Image.new("L", (1000, 300), 255)
        ImageDraw.Draw(img).text((60, 120), f"Anexo {n} escaneado sin texto", fill=0)
        paginas.append(img)
    pdf = tmp_path / "mixto.pdf"
    paginas[0].save(pdf, "PDF", resolution=150, save_all=True, append_images=paginas[1:])

    doc = loaders.load(pdf)
    assert doc.meta.get("ocr") is True
    assert len(doc.pages) == 4
