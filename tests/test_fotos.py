"""Fotos como documentos: conversion a PDF, numero de pagina y orden propuesto."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader

from esperar_trabajo import ClienteQueEspera
from labrag import api, config, db, ocr
from labrag.ingest import fechas, imagenes, incorporar, loaders, ordenar

OCR_USABLE = ocr.comprobar()["usable"]
necesita_ocr = pytest.mark.skipif(not OCR_USABLE, reason="sin tesseract con spa+eus")

_FUENTE = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def foto(ruta: Path, lineas: list[str], pie: str | None = None, tomada: dt.datetime | None = None,
         girar: int = 0) -> Path:
    """Una 'foto' de pagina: fondo claro, texto, pie opcional y EXIF opcional."""
    fuente = ImageFont.truetype(_FUENTE, 34) if Path(_FUENTE).exists() else None
    im = Image.new("RGB", (1700, 2300), (250, 248, 240))
    d = ImageDraw.Draw(im)
    for i, linea in enumerate(lineas):
        d.text((120, 150 + 60 * i), linea, fill=(20, 20, 20), font=fuente)
    if pie:
        d.text((800, 2150), pie, fill=(20, 20, 20), font=fuente)
    if girar:
        im = im.rotate(girar, expand=True)
    exif = Image.Exif()
    if tomada:
        sub = exif.get_ifd(0x8769)
        sub[36867] = tomada.strftime("%Y:%m:%d %H:%M:%S")
        exif[0x8769] = sub
    im.save(ruta, "JPEG", quality=85, exif=exif.tobytes())
    return ruta


# ------------------------------------------------------- numero de pagina


@pytest.mark.parametrize(
    "pie, esperado",
    [
        ("3", (3, None)),
        ("- 3 -", (3, None)),
        ("3/5", (3, 5)),
        ("3 / 5", (3, 5)),
        ("Página 3 de 5", (3, 5)),
        ("Pág. 2", (2, None)),
        ("Page 4 of 9", (4, 9)),
        ("3. orria", (3, None)),
        ("Orrialdea 7", (7, None)),
        ("Hoja 2", (2, None)),
    ],
)
def test_lee_el_numero_de_pagina_del_pie(pie, esperado):
    texto = "ACTA\nTexto del acta con varias lineas.\nOtra linea de contenido.\n" + pie
    assert ordenar.numero_de_pagina(texto) == esperado


@pytest.mark.parametrize(
    "texto",
    [
        "ACTA\nSe acuerdan 3 dias de libre disposicion para todo el personal de la casa.\nFin",
        "ACTA\nTexto\nSe levanta la sesion a las 13:30",
        "ACTA\nTexto\n7/5",  # pagina mayor que el total: no es un numero de pagina
        "Texto sin numeros",
    ],
)
def test_no_confunde_datos_con_numeros_de_pagina(texto):
    assert ordenar.numero_de_pagina(texto) == (None, None)


# ------------------------------------------------------------------ orden


def f(i, nombre, pagina=None, tomada=None, texto=""):
    return ordenar.Foto(indice=i, nombre=nombre, ruta=Path(nombre), texto=texto,
                        pagina=pagina, tomada=tomada)


def nombres(resultado):
    return [x.nombre for x in resultado["fotos"]]


def test_todas_numeradas_mandan_los_numeros():
    fotos = [f(0, "c.jpg", 3), f(1, "a.jpg", 1), f(2, "b.jpg", 2)]
    r = ordenar.ordenar(fotos, usar_ia=False)
    assert nombres(r) == ["a.jpg", "b.jpg", "c.jpg"]
    assert all(x.motivo == "zenbakia" and x.seguro for x in r["fotos"])


def test_sin_numeros_ordena_por_hora_y_si_no_por_nombre():
    t = dt.datetime(2025, 6, 17, 10)
    por_hora = [f(0, "IMG_9.jpg", tomada=t + dt.timedelta(minutes=2)),
                f(1, "IMG_10.jpg", tomada=t)]
    r = ordenar.ordenar(por_hora, usar_ia=False)
    assert nombres(r) == ["IMG_10.jpg", "IMG_9.jpg"]
    assert {x.motivo for x in r["fotos"]} == {"ordua"}

    # Si falta la hora en alguna, nombre en orden natural (IMG_9 < IMG_10).
    por_nombre = [f(0, "IMG_10.jpg", tomada=t), f(1, "IMG_9.jpg")]
    r = ordenar.ordenar(por_nombre, usar_ia=False)
    assert nombres(r) == ["IMG_9.jpg", "IMG_10.jpg"]
    assert {x.motivo for x in r["fotos"]} == {"izena"}
    assert not any(x.seguro for x in r["fotos"])


def test_las_sin_numero_van_tras_la_numerada_que_las_precede():
    fotos = [f(0, "1.jpg", 1), f(1, "2.jpg"), f(2, "3.jpg", 3), f(3, "4.jpg"), f(4, "0.jpg", 2)]
    # Por nombre: 0(p2) 1(p1) 2(-) 3(p3) 4(-)
    r = ordenar.ordenar(fotos, usar_ia=False)
    assert nombres(r) == ["1.jpg", "2.jpg", "0.jpg", "3.jpg", "4.jpg"]


def test_numeros_repetidos_no_cuentan():
    fotos = [f(0, "a.jpg", 2), f(1, "b.jpg", 2), f(2, "c.jpg", 1)]
    r = ordenar.ordenar(fotos, usar_ia=False)
    seguros = [x.nombre for x in r["fotos"] if x.seguro]
    assert seguros == ["c.jpg"]


def test_la_ia_coloca_las_paginas_sin_numero(monkeypatch):
    fotos = [f(0, "a.jpg"), f(1, "b.jpg", 1), f(2, "c.jpg")]
    monkeypatch.setattr(ordenar, "preguntar_ia", lambda fs: [1, 2, 0])
    r = ordenar.ordenar(fotos)
    assert nombres(r) == ["b.jpg", "c.jpg", "a.jpg"]
    assert r["ia"]["used"] is True
    assert [x.motivo for x in r["fotos"]] == ["zenbakia", "ia", "ia"]


def test_si_la_ia_contradice_los_numeros_se_descarta(monkeypatch):
    fotos = [f(0, "a.jpg", 2), f(1, "b.jpg", 1), f(2, "c.jpg")]
    monkeypatch.setattr(ordenar, "preguntar_ia", lambda fs: [0, 1, 2])  # 2 antes que 1
    r = ordenar.ordenar(fotos)
    assert r["ia"]["used"] is False
    assert "contradice" in r["ia"]["error"]
    orden = nombres(r)
    assert orden[0] == "b.jpg" and orden.index("b.jpg") < orden.index("a.jpg")


def test_si_la_ia_falla_queda_el_orden_heuristico(monkeypatch):
    def revienta(fs):
        raise ConnectionError("sin red")

    monkeypatch.setattr(ordenar, "preguntar_ia", revienta)
    r = ordenar.ordenar([f(0, "b.jpg"), f(1, "a.jpg")])
    assert nombres(r) == ["a.jpg", "b.jpg"]
    assert r["ia"] == {"used": False, "error": "sin red"}


def test_la_respuesta_de_la_ia_se_valida(monkeypatch):
    class Gen:
        def __init__(self, texto):
            self.texto = texto

        def completar(self, mensajes, sesion, max_tokens, extra=None):
            assert "a.jpg" in mensajes[1]["content"], "la IA recibe el nombre y el texto"
            if not self.texto:
                raise ValueError("respuesta vacia (finish_reason=length)")
            return self.texto

    from labrag import generation

    fotos = [f(0, "a.jpg", texto="principio"), f(1, "b.jpg")]
    monkeypatch.setattr(generation, "get_generator", lambda: Gen('Claro: {"orden": [2, 1]}'))
    assert ordenar.preguntar_ia(fotos) == [1, 0]
    monkeypatch.setattr(generation, "get_generator", lambda: Gen('{"orden": [1, 1]}'))
    with pytest.raises(ValueError, match="incompleto o repetido"):
        ordenar.preguntar_ia(fotos)
    monkeypatch.setattr(generation, "get_generator", lambda: Gen("no se"))
    with pytest.raises(ValueError, match="JSON"):
        ordenar.preguntar_ia(fotos)


def test_si_la_ia_se_queda_razonando_reintenta_sin_razonamiento(monkeypatch):
    """Visto en produccion: el modelo gastaba todo max_tokens pensando y la
    respuesta llegaba vacia."""
    from labrag import generation

    llamadas = []

    class Gen:
        def completar(self, mensajes, sesion, max_tokens, extra=None):
            llamadas.append(extra)
            if extra.get("reasoning_effort"):
                raise ValueError("respuesta vacia (finish_reason=length)")
            return '{"orden": [2, 1]}'

    monkeypatch.setattr(generation, "get_generator", lambda: Gen())
    assert ordenar.preguntar_ia([f(0, "a.jpg"), f(1, "b.jpg")]) == [1, 0]
    assert llamadas == [{"reasoning_effort": "low"}, {"thinking": {"type": "disabled"}}]


# ------------------------------------------------------ imagenes -> PDF


def test_fecha_de_la_foto_y_union_en_pdf(tmp_path):
    t = dt.datetime(2025, 6, 17, 14, 5, 12)
    a = foto(tmp_path / "a.jpg", ["Uno"], tomada=t + dt.timedelta(minutes=1))
    b = foto(tmp_path / "b.jpg", ["Dos"], tomada=t)
    assert imagenes.fecha_toma(a) == t + dt.timedelta(minutes=1)

    salida = imagenes.unir_en_pdf([a, b], tmp_path / "acta.pdf")
    lector = PdfReader(str(salida))
    assert len(lector.pages) == 2
    # La fecha del PDF es la de la primera foto, no la de hoy.
    assert lector.metadata.creation_date.date() == dt.date(2025, 6, 17)
    # Y queda como fecha del documento, aunque el PDF no tenga texto ni el
    # nombre fecha: es el dia en que se fotografio el acta.
    assert fechas.fecha_documento(salida, []) == (dt.date(2025, 6, 17), "foto")
    assert fechas.fecha_documento(a, []) == (dt.date(2025, 6, 17), "foto")


def test_las_imagenes_son_de_la_familia_pdf():
    partes = [incorporar.Parte("a.jpg", Path("x")), incorporar.Parte("b.pdf", Path("y")),
              incorporar.Parte("c.HEIC", Path("z"))]
    assert incorporar.familia(partes) == "pdf"
    assert ".jpg" in loaders.SUPPORTED and ".heic" in loaders.SUPPORTED


# ------------------------------------------------------------- con OCR real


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


def subida(ruta: Path) -> tuple:
    return ("files", (ruta.name, ruta.read_bytes(), "image/jpeg"))


@necesita_ocr
def test_propone_el_orden_por_numero_y_endereza_fotos(client, tmp_path):
    t = dt.datetime(2025, 6, 17, 14)
    p2 = foto(tmp_path / "IMG_1.jpg", ["Segunda pagina del acta de la reunion."], pie="2/3",
              tomada=t, girar=90)
    p1 = foto(tmp_path / "IMG_2.jpg", ["ACTA DE LA REUNION DEL COMITE"], pie="1/3",
              tomada=t + dt.timedelta(seconds=30))
    p3 = foto(tmp_path / "IMG_3.jpg", ["Se levanta la sesion."], pie="3/3",
              tomada=t + dt.timedelta(seconds=60))

    r = client.post("/incorporate/order", params={"ai": False},
                    files=[subida(p2), subida(p1), subida(p3)])
    assert r.status_code == 200, r.text
    orden = r.json()["order"]
    assert [o["name"] for o in orden] == ["IMG_2.jpg", "IMG_1.jpg", "IMG_3.jpg"]
    assert [o["index"] for o in orden] == [1, 0, 2], "index = posicion en la subida"
    assert all(o["reason"] == "zenbakia" and o["sure"] for o in orden)
    assert orden[1]["page"] == 2, "la foto tumbada se lee igual"
    assert orden[0]["thumbnail"].startswith("data:image/jpeg;base64,")


def test_ordenar_solo_admite_imagenes(client, tmp_path):
    texto = tmp_path / "notas.txt"
    texto.write_text("hola")
    r = client.post("/incorporate/order",
                    files=[("files", ("notas.txt", texto.read_bytes(), "text/plain"))])
    assert r.status_code == 422
    assert "irudiak bakarrik" in r.json()["detail"]


@necesita_ocr
def test_incorpora_fotos_como_un_pdf_con_ocr(client, docs, tmp_path, db_conn):
    t = dt.datetime(2025, 6, 17, 14)
    a = foto(tmp_path / "a.jpg", ["ACTA DE LA REUNION", "Bilbao, 17 de junio de 2025"], tomada=t)
    b = foto(tmp_path / "b.jpg", ["Acuerdos sobre las bolsas de trabajo."],
             tomada=t + dt.timedelta(minutes=1))

    r = client.post("/incorporate", files=[subida(a), subida(b)],
                    data={"folder": "Aktak", "name": "Acta fotos"})
    assert r.status_code == 201, r.text
    assert r.json()["path"] == "Aktak/Acta fotos.pdf"
    final = docs / "Aktak" / "Acta fotos.pdf"
    assert len(PdfReader(str(final)).pages) == 2

    fila = db_conn.execute(
        "SELECT document_date, page_count, meta->>'ocr' AS ocr FROM documents "
        "WHERE source_path = %s", ("Aktak/Acta fotos.pdf",)
    ).fetchone()
    assert fila["ocr"] == "true", "las fotos pasan por OCR"
    assert fila["page_count"] == 2
    assert str(fila["document_date"]) == "2025-06-17"
    texto = " ".join(
        x["content"] for x in db_conn.execute(
            "SELECT content FROM chunks c JOIN documents d ON d.id = c.document_id "
            "WHERE d.source_path = %s", ("Aktak/Acta fotos.pdf",)
        ).fetchall()
    )
    assert "bolsas de trabajo" in texto


@necesita_ocr
def test_una_foto_suelta_en_la_carpeta_se_indexa(docs, tmp_path):
    ruta = foto(docs / "Aktak" / "pizarra.jpg", ["Calendario laboral de 2026 aprobado."])
    doc = loaders.load(ruta)
    assert doc.meta["from_image"] and doc.meta["ocr"]
    assert "Calendario laboral" in doc.pages[0].content


@necesita_ocr
def test_la_foto_tumbada_se_endereza_en_el_pdf(client, docs, tmp_path):
    tumbada = foto(tmp_path / "tumbada.jpg",
                   ["ACTA DE LA REUNION", "Texto suficiente para leer la pagina."], pie="1/2",
                   girar=90)
    derecha = foto(tmp_path / "derecha.jpg", ["Segunda pagina del acta."], pie="2/2")
    orden = client.post("/incorporate/order", params={"ai": False},
                        files=[subida(derecha), subida(tumbada)]).json()["order"]
    assert [o["name"] for o in orden] == ["tumbada.jpg", "derecha.jpg"]
    assert orden[0]["rotation"] in (90, 270) and orden[1]["rotation"] == 0

    r = client.post(
        "/incorporate",
        files=[subida(tumbada), subida(derecha)],
        data={"folder": "", "name": "Enderezada",
              "rotations": json.dumps([o["rotation"] for o in orden])},
    )
    assert r.status_code == 201, r.text
    for pagina in PdfReader(str(docs / "Enderezada.pdf")).pages:
        assert pagina.mediabox.height > pagina.mediabox.width, "vertical, como un A4"
