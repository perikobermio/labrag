"""Tests de generacion. No llaman a ninguna API: usan un generador falso.

Lo que se verifica aqui es lo que NO depende del proveedor: el prompt anclado,
la resolucion de citas y el contrato del endpoint. Eso es lo que se mantiene
igual aunque cambie el modelo.
"""
from __future__ import annotations

import json

import pytest

from labrag import config, generation
from labrag.generation.base import build_user_prompt, resolve_citations
from labrag.retrieval.base import Hit


def hit(n: int, contenido: str, titulo="convenio", heading="Articulo 34") -> Hit:
    return Hit(
        chunk_id=100 + n,
        document_id=7,
        title=titulo,
        doc_type="convenio",
        heading_path=heading,
        page_from=n,
        page_to=n,
        paginated=True,
        content=contenido,
        snippet=contenido[:40],
        score=1.0 / n,
        matched_by="tsquery",
    )


HITS = [hit(1, "Los cambios de turno se avisan con 48 horas."),
        hit(2, "El permiso retribuido requiere justificacion.", heading="Articulo 35")]


# ------------------------------------------------------------------ prompt


def test_el_prompt_numera_los_fragmentos_desde_uno():
    prompt = build_user_prompt("¿cuánto preaviso?", HITS)
    assert "[1] convenio · Articulo 34 · 1. or." in prompt
    assert "[2] convenio · Articulo 35 · 2. or." in prompt
    assert "48 horas" in prompt
    assert prompt.rstrip().endswith("Pregunta: ¿cuánto preaviso?")


def test_el_sistema_prohibe_salirse_de_los_fragmentos():
    from labrag.generation.base import SYSTEM_PROMPT

    assert "ÚNICAMENTE" in SYSTEM_PROMPT
    assert "No lo encuentro en la documentación disponible" in SYSTEM_PROMPT


# ------------------------------------------------------------------ citas


def test_cita_valida_se_resuelve_al_fragmento():
    citas, invalidas = resolve_citations("Con 48 horas [1].", HITS)
    assert invalidas == []
    assert [c.marker for c in citas] == [1]
    assert citas[0].chunk_id == 101
    assert citas[0].page_from == 1


def test_varias_citas_en_orden_y_sin_repetir():
    citas, _ = resolve_citations("Primero [2], y ademas [1]. Ver tambien [2].", HITS)
    assert [c.marker for c in citas] == [2, 1]


def test_cita_inventada_se_denuncia_y_no_se_borra():
    """Si el modelo cita un fragmento que no existe, hay que verlo."""
    texto = "Segun el articulo 99 [7], no hay preaviso."
    citas, invalidas = resolve_citations(texto, HITS)
    assert citas == []
    assert invalidas == [7]


def test_respuesta_sin_citas():
    citas, invalidas = resolve_citations("No lo encuentro en la documentación.", HITS)
    assert (citas, invalidas) == ([], [])


def test_pagina_omitida_si_el_documento_no_pagina():
    sin_paginas = [hit(1, "texto")]
    sin_paginas[0].paginated = False
    citas, _ = resolve_citations("Ahi [1].", sin_paginas)
    assert citas[0].page_from is None


# ------------------------------------------------------------- proveedores


def test_sin_proveedor_la_generacion_no_esta_disponible(monkeypatch):
    monkeypatch.setattr(config, "LLM_PROVIDER", "none")
    assert generation.describe()["enabled"] is False
    with pytest.raises(generation.GeneratorUnavailable, match="modo busqueda"):
        generation.get_generator()


def test_proveedor_desconocido_lo_dice(monkeypatch):
    monkeypatch.setattr(config, "LLM_PROVIDER", "otro")
    with pytest.raises(generation.GeneratorUnavailable, match="desconocido"):
        generation.get_generator()


# -------------------------------------------------------------- endpoint /ask


class GeneradorFalso:
    """Generador de mentirijillas: devuelve un texto fijo, trozo a trozo."""

    provider = "falso"
    model = "test-1"

    def __init__(self, texto: str):
        self.texto = texto
        self.visto: dict | None = None

    def stream(self, question, hits, history=None):
        self.visto = {
            "question": question,
            "hits": len(hits),
            "primer_titulo": hits[0].title if hits else None,
            "history": list(history or []),
        }
        for palabra in self.texto.split(" "):
            yield palabra + " "

    def usage(self):
        return {"input_tokens": 10, "output_tokens": 5}


@pytest.fixture
def cliente_llm(db_conn, tmp_path, monkeypatch):
    """API con corpus real y un generador falso enchufado."""
    from fastapi.testclient import TestClient

    from labrag import api, db
    from labrag.ingest import pipeline
    from make_pdf import make_pdf

    pipeline.ingest_file(
        db_conn,
        make_pdf(
            tmp_path / "convenio.pdf",
            ["Articulo 34. Cambios de turno.\n"
             "Los cambios de turno deberan comunicarse con 48 horas de antelacion."],
        ),
        "convenio",
        force=False,
    )
    db.close_pool()

    def instalar(texto: str) -> GeneradorFalso:
        gen = GeneradorFalso(texto)
        monkeypatch.setattr(generation, "get_generator", lambda: gen)
        monkeypatch.setattr(api.generation, "get_generator", lambda: gen)
        return gen

    with TestClient(api.app) as c:
        yield c, instalar
    db.close_pool()


def sse_eventos(texto: str) -> list[tuple[str, dict]]:
    """Parte una respuesta SSE en (evento, datos)."""
    salida = []
    for bloque in texto.strip().split("\n\n"):
        lineas = dict(
            linea.split(": ", 1) for linea in bloque.splitlines() if ": " in linea
        )
        if "event" in lineas:
            salida.append((lineas["event"], json.loads(lineas["data"])))
    return salida


def test_ask_sin_stream_devuelve_respuesta_y_citas(cliente_llm):
    client, instalar = cliente_llm
    gen = instalar("Deben avisarte con 48 horas de antelación [1].")

    body = client.post("/ask", params={"q": "cambio de turno", "stream": False}).json()

    assert body["answer"].startswith("Deben avisarte")
    assert body["chunks"], "la respuesta lleva siempre los fragmentos usados"
    assert body["citations"][0]["chunk_id"] == body["chunks"][0]["chunk_id"]
    assert body["invalid_markers"] == []
    assert body["llm"] == {
        "provider": "falso", "model": "test-1", "input_tokens": 10, "output_tokens": 5
    }
    # y el generador recibio la pregunta y los fragmentos
    assert gen.visto == {"question": "cambio de turno", "hits": 1,
                         "primer_titulo": "convenio", "history": []}


def test_ask_denuncia_citas_inventadas(cliente_llm):
    client, instalar = cliente_llm
    instalar("Segun el articulo 99 [4], no hay preaviso.")

    body = client.post("/ask", params={"q": "cambio de turno", "stream": False}).json()
    assert body["invalid_markers"] == [4]
    assert body["citations"] == []
    assert "[4]" in body["answer"], "el texto no se manipula: se informa del problema"


def test_ask_en_streaming(cliente_llm):
    client, instalar = cliente_llm
    instalar("Con 48 horas [1].")

    with client.stream("POST", "/ask", params={"q": "cambio de turno"}) as res:
        assert res.headers["content-type"].startswith("text/event-stream")
        eventos = sse_eventos(res.read().decode())

    tipos = [e for e, _ in eventos]
    assert tipos[0] == "chunks", "los fragmentos llegan antes que el texto"
    assert tipos[-1] == "done"
    assert "delta" in tipos
    texto = "".join(d["text"] for e, d in eventos if e == "delta")
    assert texto.strip() == "Con 48 horas [1]."
    final = eventos[-1][1]
    assert final["citations"][0]["marker"] == 1


def test_un_fallo_al_cerrar_la_respuesta_llega_como_evento(cliente_llm, monkeypatch):
    """Si algo falla tras el ultimo token (citas, cache), no se corta el stream:
    el navegador recibe un evento error en vez de un 'Error in input stream'."""
    from labrag import api

    client, instalar = cliente_llm
    instalar("Con 48 horas [1].")

    def revienta(*a, **k):
        raise RuntimeError("cache caida")

    monkeypatch.setattr(api.cache, "guardar", revienta)
    with client.stream("POST", "/ask", params={"q": "cambio de turno", "nocache": True}) as res:
        eventos = sse_eventos(res.read().decode())

    assert eventos[-1][0] == "error"
    assert "cache caida" in eventos[-1][1]["detail"]
    assert "delta" in [e for e, _ in eventos], "el texto ya enviado no se pierde"


def test_ask_sin_resultados_no_llama_al_modelo(cliente_llm):
    client, instalar = cliente_llm
    gen = instalar("esto no deberia generarse")

    body = client.post(
        "/ask", params={"q": "zorionak zuri urtebetetzean", "stream": False}
    ).json()
    assert body["answer"] is None
    assert body["chunks"] == []
    assert "no se ha consultado" in body["note"]
    assert gen.visto is None, "sin fragmentos no hay nada que anclar: no se llama"


def test_ask_sin_llm_configurada_da_503(cliente_llm, monkeypatch):
    client, _ = cliente_llm
    from labrag import api

    def sin_llm():
        raise generation.GeneratorUnavailable("no hay LLM configurada")

    monkeypatch.setattr(api.generation, "get_generator", sin_llm)
    r = client.post("/ask", params={"q": "turno"})
    assert r.status_code == 503
    assert "no hay LLM" in r.json()["detail"]


def test_error_del_modelo_llega_al_navegador(cliente_llm):
    client, instalar = cliente_llm

    class Explota(GeneradorFalso):
        def stream(self, question, hits, history=None):
            yield "empiezo a "
            raise RuntimeError("se cayo el modelo")

    gen = Explota("")
    from labrag import api

    api.generation.get_generator = lambda: gen  # type: ignore[assignment]
    try:
        with client.stream("POST", "/ask", params={"q": "cambio de turno"}) as res:
            eventos = sse_eventos(res.read().decode())
    finally:
        import importlib

        importlib.reload(api.generation)
    assert [e for e, _ in eventos][-1] == "error"
    assert "se cayo el modelo" in eventos[-1][1]["detail"]


def test_health_informa_del_estado_de_la_llm(cliente_llm, monkeypatch):
    client, _ = cliente_llm  # sin generador falso: se mide el estado real
    monkeypatch.setattr(config, "LLM_PROVIDER", "none")
    llm = client.get("/health").json()["llm"]
    assert llm["enabled"] is False
    assert "modo busqueda" in llm["reason"]


# ------------------------------------------------- variantes de cita por modelo


@pytest.mark.parametrize(
    "crudo,esperado",
    [
        ("Con 48 horas [1].", "Con 48 horas [1]."),
        # lo que emiten los modelos gpt-oss
        ("Son 22 días【1†L1-L4】.", "Son 22 días[1]."),
        ("Ver【2†L5】y【1†L1】.", "Ver[2]y[1]."),
        # listas y prosa de modelos pequeños
        ("Según [1, 3] procede.", "Según [1][3] procede."),
        ("Ver [Fragmento 2].", "Ver [2]."),
        # no se toca lo que no es una cita
        ("El artículo 34.2 dice algo.", "El artículo 34.2 dice algo."),
        # un numero de 4 cifras no es una cita: se deja intacto
        ("Un intervalo [2020] no es cita", "Un intervalo [2020] no es cita"),
    ],
)
def test_normaliza_las_variantes_de_cita(crudo, esperado):
    from labrag.generation.base import normalize_markers

    assert normalize_markers(crudo) == esperado


def test_las_citas_de_gpt_oss_se_resuelven():
    """Antes de normalizar, estas respuestas parecían no tener fuentes."""
    texto = "Los fragmentos dicen 22 días【1†L1-L4】y también【2†L1-L4】."
    citas, invalidas = resolve_citations(texto, HITS)
    assert [c.marker for c in citas] == [1, 2]
    assert invalidas == []


# ------------------------------------------------------------------- cache


def test_la_segunda_vez_no_llama_al_modelo(cliente_llm):
    """Un F5 no debe gastar cuota: la URL lleva la pregunta."""
    client, instalar = cliente_llm
    gen = instalar("Con 48 horas [1].")

    primera = client.post("/ask", params={"q": "cambio de turno", "stream": False}).json()
    assert primera["cached"] is False
    assert gen.visto is not None

    gen.visto = None
    segunda = client.post("/ask", params={"q": "cambio de turno", "stream": False}).json()
    assert segunda["cached"] is True
    assert gen.visto is None, "no debe volver a llamar al generador"
    assert segunda["answer"] == primera["answer"]
    assert segunda["citations"] == primera["citations"]


def test_la_cache_ignora_tildes_y_mayusculas(cliente_llm):
    client, instalar = cliente_llm
    instalar("Con 48 horas [1].")
    client.post("/ask", params={"q": "cambio de turno", "stream": False})
    otra = client.post(
        "/ask", params={"q": "  ¿CAMBIO DE TÚRNO?  ", "stream": False}
    ).json()
    assert otra["cached"] is True


def test_nocache_fuerza_regenerar(cliente_llm):
    client, instalar = cliente_llm
    gen = instalar("Con 48 horas [1].")
    client.post("/ask", params={"q": "cambio de turno", "stream": False})
    gen.visto = None
    body = client.post(
        "/ask", params={"q": "cambio de turno", "stream": False, "nocache": True}
    ).json()
    assert body["cached"] is False
    assert gen.visto is not None


def test_cambiar_el_corpus_invalida_la_cache(cliente_llm, db_conn, tmp_path):
    """Si se ingiere algo nuevo, las respuestas viejas dejan de valer."""
    from make_pdf import make_pdf

    from labrag.ingest import pipeline

    client, instalar = cliente_llm
    gen = instalar("Con 48 horas [1].")
    client.post("/ask", params={"q": "cambio de turno", "stream": False})

    pipeline.ingest_file(
        db_conn,
        make_pdf(tmp_path / "otro.pdf", ["Articulo 90. Turnos de noche.\nSe pagan aparte."]),
        "convenio",
        force=False,
    )
    gen.visto = None
    body = client.post("/ask", params={"q": "cambio de turno", "stream": False}).json()
    assert body["cached"] is False, "el corpus cambió: hay que regenerar"
    assert gen.visto is not None


def test_no_se_cachea_una_respuesta_con_citas_inventadas(cliente_llm):
    """Cachear una respuesta sospechosa la perpetuaría."""
    client, instalar = cliente_llm
    gen = instalar("Segun el articulo 99 [9], no hay preaviso.")

    primera = client.post("/ask", params={"q": "cambio de turno", "stream": False}).json()
    assert primera["invalid_markers"] == [9]
    gen.visto = None
    segunda = client.post("/ask", params={"q": "cambio de turno", "stream": False}).json()
    assert segunda["cached"] is False
    assert gen.visto is not None


def test_se_puede_vaciar_la_cache(cliente_llm):
    client, instalar = cliente_llm
    instalar("Con 48 horas [1].")
    client.post("/ask", params={"q": "cambio de turno", "stream": False})
    assert client.delete("/cache").json()["deleted"] == 1
    body = client.post("/ask", params={"q": "cambio de turno", "stream": False}).json()
    assert body["cached"] is False


def test_la_cache_tambien_sirve_en_streaming(cliente_llm):
    client, instalar = cliente_llm
    instalar("Con 48 horas [1].")
    client.post("/ask", params={"q": "cambio de turno", "stream": False})

    with client.stream("POST", "/ask", params={"q": "cambio de turno"}) as res:
        eventos = sse_eventos(res.read().decode())
    assert [e for e, _ in eventos] == ["done"], "de caché llega de una vez"
    assert eventos[0][1]["cached"] is True
    assert eventos[0][1]["answer"]


def test_sin_streaming_el_error_del_proveedor_es_un_codigo_http(cliente_llm):
    """Un 500 pelado no dice nada; el límite de cuota debe verse como tal."""
    client, instalar = cliente_llm

    class Limitado(GeneradorFalso):
        def stream(self, question, hits, history=None):
            raise RuntimeError("OpenCode devolvio 429 (limite de uso de la suscripcion)")
            yield  # pragma: no cover

    from labrag import api

    gen = Limitado("")
    api.generation.get_generator = lambda: gen  # type: ignore[assignment]
    try:
        r = client.post("/ask", params={"q": "cambio de turno", "stream": False})
    finally:
        import importlib

        importlib.reload(api.generation)
    assert r.status_code == 429
    assert "429" in r.json()["detail"]


# --------------------------------------------------------------- historial


def preguntar(client, q: str, historial: list[tuple[str, str]] | None = None) -> dict:
    return client.post(
        "/ask",
        params={"q": q, "stream": False},
        json={"history": [{"q": p, "a": r} for p, r in (historial or [])]},
    ).json()


def test_el_historial_llega_al_modelo(cliente_llm):
    client, instalar = cliente_llm
    gen = instalar("Con 48 horas [1].")

    body = preguntar(
        client, "¿y si son dos días?",
        [("¿con cuánta antelación avisan de un cambio de turno?", "48 horas [1].")],
    )
    assert body["history_turns"] == 1
    turnos = gen.visto["history"]
    assert len(turnos) == 1
    assert turnos[0].pregunta.endswith("cambio de turno?")
    assert turnos[0].respuesta == "48 horas [1]."
    # y la pregunta que se le manda al modelo es la original, no la ampliada
    assert gen.visto["question"] == "¿y si son dos días?"


def test_una_pregunta_de_seguimiento_amplia_la_busqueda(cliente_llm):
    """Sin esto, "¿y si...?" no tiene ninguna palabra util para buscar."""
    client, instalar = cliente_llm
    instalar("Con 48 horas [1].")

    body = preguntar(
        client, "¿y en el turno de noche?",
        [("cambio de turno", "Con 48 horas [1].")],
    )
    assert body["search_query"] == "cambio de turno ¿y en el turno de noche?"


def test_una_pregunta_autonoma_no_se_amplia(cliente_llm):
    client, instalar = cliente_llm
    instalar("Con 48 horas [1].")
    body = preguntar(
        client, "¿Con cuánta antelación avisan de un cambio de turno?",
        [("cuantas vacaciones tengo", "22 días [1].")],
    )
    assert body["search_query"] is None


def test_el_historial_se_recorta_a_los_ultimos_turnos(cliente_llm, monkeypatch):
    client, instalar = cliente_llm
    gen = instalar("Con 48 horas [1].")
    monkeypatch.setattr(config, "HISTORY_TURNS", 10)

    historial = [(f"pregunta {i}", f"respuesta {i}") for i in range(25)]
    preguntar(client, "cambio de turno", historial)
    turnos = gen.visto["history"]
    assert len(turnos) == 10, "se guardan los 10 ultimos"
    assert turnos[0].pregunta == "pregunta 15"
    assert turnos[-1].pregunta == "pregunta 24"


def test_el_tope_de_tokens_manda_sobre_el_de_turnos(cliente_llm, monkeypatch):
    """El historial compite con los fragmentos por el límite del proveedor."""
    client, instalar = cliente_llm
    gen = instalar("Con 48 horas [1].")
    monkeypatch.setattr(config, "HISTORY_MAX_TOKENS", 400)

    historial = [(f"pregunta {i} de turno", "respuesta larga " * 20) for i in range(10)]
    preguntar(client, "cambio de turno", historial)
    turnos = gen.visto["history"]
    assert 0 < len(turnos) < 10, "el tope de tokens debe recortar"
    assert turnos[-1].pregunta == "pregunta 9 de turno", "se conservan los recientes"


def test_si_ni_un_turno_cabe_se_conserva_el_ultimo_recortado(cliente_llm, monkeypatch):
    """Quedarse sin historial es peor: el turno anterior resuelve los "eso"."""
    client, instalar = cliente_llm
    gen = instalar("Con 48 horas [1].")
    monkeypatch.setattr(config, "HISTORY_MAX_TOKENS", 40)

    historial = [("cambio de turno antiguo", "x" * 4000),
                 ("cambio de turno reciente", "y" * 4000)]
    preguntar(client, "cambio de turno", historial)
    turnos = gen.visto["history"]
    assert len(turnos) == 1
    assert turnos[0].pregunta == "cambio de turno reciente"
    assert turnos[0].respuesta.endswith("[…]")
    assert len(turnos[0].respuesta) < 4000


def test_el_mismo_texto_con_otro_contexto_no_reusa_la_cache(cliente_llm):
    """"¿y si son dos días?" significa otra cosa según lo anterior."""
    client, instalar = cliente_llm
    gen = instalar("Con 48 horas [1].")

    primera = preguntar(client, "¿y eso?", [("cambio de turno", "48 horas [1].")])
    assert primera["cached"] is False
    repetida = preguntar(client, "¿y eso?", [("cambio de turno", "48 horas [1].")])
    assert repetida["cached"] is True

    gen.visto = None
    otro = preguntar(client, "¿y eso?", [("cambio de turno de noche", "48 horas [1].")])
    assert otro["cached"] is False, "otro contexto, otra respuesta"


def test_el_streaming_anuncia_quien_contesta_antes_de_acabar(cliente_llm):
    """La interfaz debe poder etiquetar la respuesta desde que empieza."""
    client, instalar = cliente_llm
    instalar("Con 48 horas [1].")

    with client.stream("POST", "/ask", params={"q": "cambio de turno"}) as res:
        eventos = sse_eventos(res.read().decode())

    tipos = [e for e, _ in eventos]
    assert tipos.index("provider") < tipos.index("delta"), (
        "el proveedor se anuncia antes del primer trozo de texto"
    )
    datos = next(d for e, d in eventos if e == "provider")
    assert datos["provider"] == "falso"
    assert datos["model"] == "test-1"


def test_una_peticion_meta_busca_dentro_del_documento_anterior(cliente_llm, db_conn):
    """El fallo real: «resúmemelo» traía 5 de 8 fragmentos de otros documentos."""
    client, instalar = cliente_llm
    instalar("Resumen: el protocolo dice X [1].")

    doc_id = db_conn.execute("SELECT id FROM documents LIMIT 1").fetchone()["id"]
    body = client.post(
        "/ask",
        params={"q": "puedes resumirmelo?", "stream": False},
        json={"history": [
            {"q": "cambio de turno", "a": "Sí, existe [1].", "docs": [doc_id]}
        ]},
    ).json()

    assert body["scoped_to_documents"] == [doc_id]
    assert body["chunks"], "debe encontrar fragmentos dentro de ese documento"
    assert all(c["document_id"] == doc_id for c in body["chunks"])


def test_una_pregunta_con_tema_propio_no_se_limita(cliente_llm, db_conn):
    client, instalar = cliente_llm
    instalar("Con 48 horas [1].")
    doc_id = db_conn.execute("SELECT id FROM documents LIMIT 1").fetchone()["id"]
    body = client.post(
        "/ask",
        params={"q": "cambio de turno", "stream": False},
        json={"history": [{"q": "otra cosa", "a": "x [1].", "docs": [doc_id]}]},
    ).json()
    assert body["scoped_to_documents"] is None


def test_el_prompt_no_deja_escaquearse_de_un_resumen():
    """El modelo pedía "un resumen oficial" en lugar de resumir lo que tenía."""
    from labrag.generation.base import SYSTEM_PROMPT

    assert "RESUMIR" in SYSTEM_PROMPT
    assert "No pidas \"un resumen oficial\"" in SYSTEM_PROMPT
    assert "trabajo de síntesis" in SYSTEM_PROMPT


def test_cambiar_el_prompt_invalida_la_cache(cliente_llm, monkeypatch):
    """El fallo real: tras arreglar una respuesta mala, la caché seguía
    sirviendo la mala."""
    from labrag import cache
    from labrag.generation import base

    client, instalar = cliente_llm
    gen = instalar("Respuesta con el prompt viejo [1].")
    primera = client.post("/ask", params={"q": "cambio de turno", "stream": False}).json()
    assert primera["cached"] is False

    # se "arregla" el prompt
    monkeypatch.setattr(base, "SYSTEM_PROMPT", base.SYSTEM_PROMPT + "\n9. Regla nueva.")
    monkeypatch.setattr(cache, "SYSTEM_PROMPT", base.SYSTEM_PROMPT)
    gen.visto = None
    segunda = client.post("/ask", params={"q": "cambio de turno", "stream": False}).json()
    assert segunda["cached"] is False, "con otro prompt hay que regenerar"
    assert gen.visto is not None


def test_cambiar_la_version_de_logica_invalida_la_cache(cliente_llm, monkeypatch):
    from labrag import cache

    client, instalar = cliente_llm
    gen = instalar("Con 48 horas [1].")
    client.post("/ask", params={"q": "cambio de turno", "stream": False})

    monkeypatch.setattr(cache, "VERSION_LOGICA", "999")
    gen.visto = None
    body = client.post("/ask", params={"q": "cambio de turno", "stream": False}).json()
    assert body["cached"] is False
    assert gen.visto is not None


def test_acotar_a_un_documento_no_reusa_la_respuesta_sin_acotar(cliente_llm, db_conn):
    """Acotar cambia los fragmentos, así que cambia la respuesta."""
    client, instalar = cliente_llm
    instalar("Con 48 horas [1].")
    doc_id = db_conn.execute("SELECT id FROM documents LIMIT 1").fetchone()["id"]

    sin_acotar = client.post(
        "/ask", params={"q": "resumemelo", "stream": False},
        json={"history": [{"q": "cambio de turno", "a": "x [1].", "docs": []}]},
    ).json()
    acotada = client.post(
        "/ask", params={"q": "resumemelo", "stream": False},
        json={"history": [{"q": "cambio de turno", "a": "x [1].", "docs": [doc_id]}]},
    ).json()
    assert sin_acotar["cached"] is False
    assert acotada["cached"] is False, "otra acotación, otra clave"


def test_el_prompt_pide_responder_en_el_idioma_de_la_pregunta():
    """La interfaz está en euskera, pero se pregunta en euskera o en castellano:
    la respuesta tiene que seguir a la pregunta, no a los fragmentos."""
    from labrag.generation.base import SYSTEM_PROMPT

    assert "mismo idioma en que está escrita la pregunta" in SYSTEM_PROMPT
    assert "euskera" in SYSTEM_PROMPT
    assert "Respondes en castellano" not in SYSTEM_PROMPT


def test_el_prompt_rechaza_listados_exhaustivos():
    from labrag.generation.base import SYSTEM_PROMPT

    assert "No puedo hacer listados completos de un documento" in SYSTEM_PROMPT
    assert "Ezin dut dokumentu baten zerrenda osorik egin" in SYSTEM_PROMPT
    assert "pregunta concreta cuya respuesta es una lista" in SYSTEM_PROMPT


def test_un_seguimiento_con_tema_propio_no_lo_pierde(cliente_llm, db_conn, tmp_path):
    """Caso real: tras hablar del convenio, "y alguna propuesta de año
    sabático?" (seguimiento por empezar con "y") se buscaba junto a la pregunta
    anterior, sus palabras copaban los puestos y el documento recien subido
    sobre el año sabatico no salia: "No lo encuentro"."""
    from labrag.ingest import pipeline
    from make_pdf import make_pdf

    pipeline.ingest_file(
        db_conn,
        make_pdf(tmp_path / "propuesta.pdf",
                 ["Propuesta de año sabático para la plantilla.\n"
                  "Se propone un año sabático retribuido parcialmente."]),
        "propuestas",
        force=False,
    )
    client, instalar = cliente_llm
    gen = instalar("Hay una propuesta [1].")

    r = client.post(
        "/ask",
        params={"q": "y alguna propuesta de año sabático", "stream": False,
                "k": 1, "retriever": "lexical"},
        json={"history": [{"q": "cambio de turno con cuanta antelacion", "a": "48 horas [1]."}]},
    ).json()
    assert r["search_query"], "sigue tratandose como seguimiento"
    assert r["chunks"][0]["title"] == "propuesta", "el tema nuevo tiene su sitio"


def test_se_puede_preguntar_solo_a_unos_documentos(cliente_llm, db_conn, tmp_path):
    """Boton "galdetu dokumentu hauei": nombrar el fichero en la pregunta no
    acotaba nada; eligiendolo, solo se busca en el."""
    from labrag.ingest import pipeline
    from make_pdf import make_pdf

    pipeline.ingest_file(
        db_conn,
        make_pdf(tmp_path / "acta.pdf", ["Acta de octubre. Cambio de turno: se propone avisar con 72 horas."]),
        "aktak",
        force=False,
    )
    acta = db_conn.execute("SELECT id FROM documents WHERE title = 'acta'").fetchone()["id"]
    convenio = db_conn.execute("SELECT id FROM documents WHERE title = 'convenio'").fetchone()["id"]
    client, instalar = cliente_llm
    gen = instalar("72 horas [1].")

    libre = preguntar(client, "cambio de turno")
    assert {c["document_id"] for c in libre["chunks"]} == {acta, convenio}

    r = client.post("/ask", params={"q": "cambio de turno", "stream": False,
                                    "documents": [acta]}).json()
    assert {c["document_id"] for c in r["chunks"]} == {acta}
    assert r["scoped_to_documents"] == [acta]
    assert gen.visto["hits"] == 1

    varios = client.post("/ask", params={"q": "cambio de turno", "stream": False,
                                         "documents": [acta, convenio]}).json()
    assert {c["document_id"] for c in varios["chunks"]} == {acta, convenio}

    busqueda = client.get("/search", params={"q": "cambio de turno", "documents": [convenio]}).json()
    assert {c["document_id"] for c in busqueda["chunks"]} == {convenio}


def test_la_eleccion_manda_sobre_la_acotacion_automatica(cliente_llm, db_conn, tmp_path):
    """"resumemelo" acota a los documentos de la respuesta anterior; si la
    persona ha elegido otros, se respetan los suyos."""
    from labrag.ingest import pipeline
    from make_pdf import make_pdf

    pipeline.ingest_file(db_conn, make_pdf(tmp_path / "acta.pdf", ["Acta. Cambio de turno con 72 horas."]),
                         "aktak", force=False)
    acta = db_conn.execute("SELECT id FROM documents WHERE title = 'acta'").fetchone()["id"]
    convenio = db_conn.execute("SELECT id FROM documents WHERE title = 'convenio'").fetchone()["id"]
    client, instalar = cliente_llm
    instalar("Resumen [1].")
    r = client.post(
        "/ask",
        params={"q": "resumemelo", "stream": False, "documents": [acta]},
        json={"history": [{"q": "cambio de turno", "a": "48 horas [1].", "docs": [convenio]}]},
    ).json()
    assert r["scoped_to_documents"] == [acta]


def test_los_fragmentos_van_del_documento_mas_reciente_al_mas_antiguo():
    """Lo mas reciente primero; a igual fecha manda la relevancia; sin fecha, al final."""
    from labrag.retrieval.base import mas_recientes_primero

    def con_fecha(n, fecha):
        h = hit(n, f"texto {n}")
        h.document_date = fecha
        return h

    hits = [con_fecha(1, "2024-01-10"), con_fecha(2, None), con_fecha(3, "2025-06-01"),
            con_fecha(4, "2024-01-10"), con_fecha(5, "2025-06-01")]
    assert [h.chunk_id for h in mas_recientes_primero(hits)] == [103, 105, 101, 104, 102]


def test_el_contexto_lleva_la_fecha_y_el_prompt_prima_lo_reciente():
    h = hit(1, "Jornada de 35 horas.")
    h.document_date = "2025-10-14"
    assert "(fecha del documento: 2025-10-14)" in build_user_prompt("jornada", [h])
    assert "(fecha del documento: sin fecha)" in build_user_prompt("jornada", [hit(2, "x")])
    from labrag.generation.base import SYSTEM_PROMPT

    assert "MÁS RECIENTE" in SYSTEM_PROMPT and "expresamente" in SYSTEM_PROMPT


def test_ask_da_a_la_ia_primero_el_acta_mas_reciente(cliente_llm, db_conn, tmp_path):
    from labrag.ingest import pipeline
    from make_pdf import make_pdf

    for nombre, fecha, texto in [
        ("vieja", "2023-02-01", "Acta. Teletrabajo: se acuerdan dos dias por semana."),
        ("nueva", "2025-11-20", "Acta. Teletrabajo: se acuerdan tres dias por semana."),
    ]:
        pipeline.ingest_file(db_conn, make_pdf(tmp_path / f"{nombre}.pdf", [texto]), "aktak", force=False)
        db_conn.execute("UPDATE documents SET document_date = %s WHERE title = %s", (fecha, nombre))
    db_conn.commit()
    client, instalar = cliente_llm
    gen = instalar("Tres dias [1].")

    r = client.post("/ask", params={"q": "teletrabajo dias por semana", "stream": False}).json()
    fechas = [c["document_date"] for c in r["chunks"] if c["document_date"]]
    assert fechas == sorted(fechas, reverse=True) and fechas[0] == "2025-11-20"
    assert r["chunks"][0]["title"] == "nueva"
    assert gen.visto["primer_titulo"] == "nueva"


def test_corregir_una_fecha_regenera_la_respuesta_cacheada(cliente_llm, db_conn):
    from labrag import cache

    antes = cache.version_corpus(db_conn)
    db_conn.execute("UPDATE documents SET document_date = '2020-01-01'")
    assert cache.version_corpus(db_conn) != antes


def test_se_puede_preguntar_a_una_carpeta_entera(cliente_llm, db_conn, tmp_path, monkeypatch):
    """Elegir "Aktak" en el selector: entran todos sus documentos (y subcarpetas),
    tambien los que se suban despues; una carpeta vacia no es "todo"."""
    from labrag.ingest import pipeline
    from make_pdf import make_pdf

    monkeypatch.setattr(config, "DOCS_PATH", tmp_path.resolve())
    for ruta, texto in [
        ("Aktak/octubre.pdf", "Acta de octubre. Cambio de turno con 72 horas."),
        ("Aktak/2025/junio.pdf", "Acta de junio. Cambio de turno con 24 horas."),
        ("Dokumentazioa/guia.pdf", "Guia. Cambio de turno: ver convenio."),
    ]:
        destino = tmp_path / ruta
        destino.parent.mkdir(parents=True, exist_ok=True)
        pipeline.ingest_file(db_conn, make_pdf(destino, [texto]), None, force=False)
    titulos = lambda r: {c["title"] for c in r["chunks"]}  # noqa: E731
    client, instalar = cliente_llm
    instalar("Respuesta [1].")

    r = client.post("/ask", params={"q": "cambio de turno", "stream": False,
                                    "folders": ["Aktak"]}).json()
    assert titulos(r) == {"octubre", "junio"}

    mixto = client.post("/ask", params={"q": "cambio de turno", "stream": False,
                                        "folders": ["Aktak/2025"], "documents": [
                                            db_conn.execute("SELECT id FROM documents WHERE title='guia'")
                                            .fetchone()["id"]]}).json()
    assert titulos(mixto) == {"junio", "guia"}

    vacia = client.post("/ask", params={"q": "cambio de turno", "stream": False,
                                        "folders": ["NoExiste"]}).json()
    assert vacia["chunks"] == [] and vacia["scoped_to_documents"] == []

    busqueda = client.get("/search", params={"q": "cambio de turno", "folders": ["Dokumentazioa"]}).json()
    assert titulos(busqueda) == {"guia"}
