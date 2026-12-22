"""Terminos poco frecuentes: que un documento pequeno no se ahogue en uno enorme.

Caso real: un acta en euskera (5 fragmentos) hablaba del "urte sabatikoa".
A "alguna propuesta de año sabatiko?" contestaban solo fragmentos del
convenio (2.500), que comparte "propuesta" y "año": el indice reduce las
palabras con reglas del castellano ('sabatiko' frente a 'sabatik' y 'sabat') y
ademas no distingue una palabra rara de una corriente.
"""
from pathlib import Path

import pytest

from labrag.ingest import pipeline
from labrag.retrieval.base import Hit, reservar_documentos_ausentes
from labrag.retrieval.hybrid import HybridRetriever
from labrag.retrieval.lexical import LexicalRetriever

# Un "convenio" grande que repite las palabras corrientes de la pregunta.
CONVENIO = [
    f"Articulo {i}. Propuesta de jornada del año {2000 + i}.\n"
    f"La propuesta de calendario para el año siguiente se negociara en la "
    f"comision paritaria, que presentara una propuesta antes de fin de año."
    for i in range(1, 61)
]
ACTA_EUSKERA = [
    "Urriko bilera. Lan denporak.\n"
    "Langile bakoitzak urte sabatikoa hartzeko aukera izango du, soldata "
    "murriztuta hilero, eta hilabete sabatikoa ere eskatu ahal izango da."
]


@pytest.fixture
def corpus(db_conn, tmp_path: Path):
    from make_pdf import make_pdf

    pipeline.ingest_file(db_conn, make_pdf(tmp_path / "convenio.pdf", CONVENIO), "convenio", force=False)
    pipeline.ingest_file(db_conn, make_pdf(tmp_path / "acta.pdf", ACTA_EUSKERA), "aktak", force=False)
    return db_conn


@pytest.mark.parametrize("pregunta", [
    "alguna propuesta de año sabatiko?",
    "¿hay alguna propuesta de año sabático?",
    "urte sabatikoa",
])
def test_el_acta_aparece_aunque_el_convenio_comparta_las_palabras_corrientes(corpus, pregunta):
    for recuperador in (LexicalRetriever(corpus), HybridRetriever(corpus)):
        try:
            hits = recuperador.search(pregunta, k=4)
        except Exception as exc:  # la hibrida sin vectores degrada a lexica
            pytest.fail(f"{type(recuperador).__name__}: {exc}")
        titulos = [h.title for h in hits]
        assert "acta" in titulos, (type(recuperador).__name__, pregunta, titulos)


def test_las_raices_toleran_euskera_y_tildes(corpus):
    lex = LexicalRetriever(corpus)
    for palabra in ("sabatiko", "sabático", "sabatikoa"):
        assert lex._raices(palabra) == ["sabat"], palabra
    assert lex._raices("año de la") == [], "raices cortas o vacias no se buscan por prefijo"


def test_un_termino_corriente_no_es_raro(corpus):
    lex = LexicalRetriever(corpus)
    hits = lex._raros({
        "q": "propuesta", "k": 10, "doc_type": None, "documents": None,
        "include_superseded": False, "start_sel": "**", "stop_sel": "**",
    })
    assert hits == [], "'propuesta' sale en casi todo el convenio: no es raro"


def _hit(chunk, doc):
    return Hit(chunk_id=chunk, document_id=doc, title=str(doc), doc_type=None,
               heading_path=None, page_from=None, page_to=None, paginated=False,
               content="", snippet="", score=0.0, matched_by="x")


def test_la_reserva_solo_actua_con_documentos_ausentes():
    top = [_hit(i, 1) for i in range(1, 6)]
    # Raros del mismo documento que ya esta: no se toca nada.
    assert reservar_documentos_ausentes(top, [_hit(9, 1)], 5) == top
    # Raros de un documento ausente: ocupan los ultimos puestos, maximo 3.
    raros = [_hit(20 + i, 2) for i in range(5)]
    nuevo = reservar_documentos_ausentes(top, raros, 5)
    assert [h.chunk_id for h in nuevo] == [1, 2, 20, 21, 22]
    assert reservar_documentos_ausentes(top, [], 5) == top
