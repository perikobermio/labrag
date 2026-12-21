"""Tests del retriever lexico contra Postgres."""
from pathlib import Path

import pytest

from labrag.ingest import pipeline
from labrag.retrieval.lexical import LexicalRetriever

CONVENIO = [
    "TITULO III\nCAPITULO II\nJornada y turnos\n\n"
    "Articulo 34. Cambios de turno.\n"
    "1. Los cambios de turno deberan comunicarse al trabajador con una "
    "antelacion minima de 48 horas, salvo fuerza mayor acreditada.",
    "Articulo 35. Permisos retribuidos.\n"
    "El personal tendra derecho a permiso retribuido por matrimonio, "
    "nacimiento de hijo o fallecimiento de familiar.",
]
MANUAL = [
    "3.2 Alta de usuario\nPara dar de alta un usuario se accede al panel de "
    "administracion y se rellena el formulario de solicitud."
]


@pytest.fixture
def corpus(db_conn, tmp_path: Path):
    from make_pdf import make_pdf

    pipeline.ingest_file(
        db_conn, make_pdf(tmp_path / "convenio.pdf", CONVENIO), "convenio", force=False
    )
    pipeline.ingest_file(
        db_conn, make_pdf(tmp_path / "manual.pdf", MANUAL), "manual", force=False
    )
    return LexicalRetriever(db_conn)


def test_encuentra_por_palabras_del_texto(corpus):
    hits = corpus.search("cambio de turno")
    assert hits
    assert "Articulo 34" in hits[0].heading_path
    assert hits[0].matched_by == "tsquery"


def test_encuentra_por_el_numero_de_articulo(corpus):
    """El heading esta dentro del tsvector, asi que "articulo 35" funciona."""
    hits = corpus.search("articulo 35")
    assert hits and "Articulo 35" in hits[0].heading_path


def test_stemming_espanol(corpus):
    """"comunicar" debe encontrar "comunicarse"."""
    hits = corpus.search("comunicar antelacion")
    assert hits and "48 horas" in hits[0].content


def test_snippet_resalta_los_terminos(corpus):
    hits = corpus.search("permiso retribuido")
    assert hits
    assert "**" in hits[0].snippet


def test_filtro_por_tipo_de_documento(corpus):
    assert corpus.search("usuario", doc_type="convenio") == []
    hits = corpus.search("usuario", doc_type="manual")
    assert hits and hits[0].doc_type == "manual"


def test_limite_k(corpus):
    """websearch_to_tsquery combina los terminos con AND, no con OR."""
    assert len(corpus.search("articulo")) >= 2
    assert len(corpus.search("articulo", k=1)) == 1


@pytest.mark.parametrize("errata", ["administracio", "turnso", "antelacio"])
def test_errata_cae_en_trigramas(corpus, errata):
    """Sin coincidencia lexica, la red de trigramas salva la consulta."""
    hits = corpus.search(errata)
    assert hits, f"{errata} deberia encontrarse por trigramas"
    assert hits[0].matched_by == "trigram"


def test_ruido_no_devuelve_nada(corpus):
    """Una consulta sin relacion no debe colarse por trigramas."""
    assert corpus.search("zorionak zuri urtebetetzean") == []


def test_sinonimo_no_tiene_coincidencia_exacta(corpus):
    """Limitacion conocida de esta fase; la resuelve la FASE 6.

    Ningun fragmento contiene todas las palabras del sinonimo, asi que la
    pasada AND no devuelve nada. Lo que salga vendra de la pasada OR (solape
    parcial de palabras) o de trigramas: relevancia lexica, no comprension
    semantica. El campo `matched_by` lo delata en los resultados.
    """
    consulta = "modificacion de jornada laboral"
    params = {
        "q": consulta, "k": 5, "doc_type": None, "include_superseded": False,
        "documents": None, "start_sel": "**", "stop_sel": "**",
    }
    assert corpus._tsquery(params) == []
    assert all(h.matched_by != "tsquery" for h in corpus.search(consulta))


def test_consulta_vacia_no_falla(corpus):
    assert corpus.search("   ") == []


def test_documento_superseded_se_excluye(corpus, db_conn):
    db_conn.execute(
        "UPDATE documents SET meta = meta || '{\"superseded\": true}'::jsonb "
        "WHERE doc_type = 'convenio'"
    )
    assert corpus.search("cambio de turno") == []
    assert corpus.search("cambio de turno", include_superseded=True)


def test_cita_legible(corpus):
    hit = corpus.search("cambio de turno")[0]
    assert hit.citation.startswith("convenio")
    assert "Articulo 34" in hit.citation
    assert "1. or." in hit.citation


def test_pregunta_en_lenguaje_natural_encuentra_el_articulo(corpus):
    """El caso que rompia: con AND, una pregunta entera no encontraba nada."""
    hits = corpus.search("¿Con cuánta antelación deben avisarme de un cambio de turno?")
    assert hits, "una pregunta en lenguaje natural debe encontrar algo"
    assert hits[0].matched_by == "tsquery_or"
    assert "Articulo 34" in hits[0].heading_path


def test_una_sola_palabra_no_dispara_la_pasada_or(corpus):
    """Con un termino, la pasada AND ya lo intento: repetirla en OR no aporta."""
    params = {
        "q": "inexistente", "k": 5, "doc_type": None, "documents": None,
        "include_superseded": False, "start_sel": "**", "stop_sel": "**",
    }
    assert corpus._tsquery_or(params) == []


def test_los_hits_traen_la_ruta_natural(corpus):
    """La interfaz enlaza el documento por su ruta en disco."""
    hit = corpus.search("cambio de turno")[0]
    assert hit.local_path.endswith(".pdf")
    assert hit.file_url.startswith("file:///")
    assert " " not in hit.file_url, "los espacios van escapados"


def test_la_ruta_natural_escapa_los_espacios(db_conn, tmp_path):
    """La carpeta real es "EITB pdf/labrag": con espacios."""
    from labrag.ingest import pipeline
    from make_pdf import make_pdf

    carpeta = tmp_path / "con espacios"
    carpeta.mkdir()
    pdf = make_pdf(carpeta / "documento final.pdf", ["Articulo 7. Teletrabajo."])
    pipeline.ingest_file(db_conn, pdf, None, force=False)

    hit = LexicalRetriever(db_conn).search("teletrabajo")[0]
    assert "%20" in hit.file_url
    assert hit.local_path == str(pdf), "la ruta local va sin escapar, tal cual"
