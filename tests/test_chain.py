"""Tests de la cadena de proveedores (relevo cuando uno falla)."""
from __future__ import annotations

import pytest

from labrag import config, generation
from labrag.generation.chain import ChainGenerator, es_reintentable


class Falso:
    """Generador de mentirijillas: contesta, o falla como se le pida."""

    def __init__(self, nombre, texto="respuesta ", error=None, tras=0):
        self.provider = nombre
        self.model = f"modelo-{nombre}"
        self.texto = texto
        self.error = error
        self.tras = tras  # trozos que emite antes de fallar
        self.llamado = False

    def stream(self, question, hits, history=None):
        self.llamado = True
        for i, palabra in enumerate(self.texto.split(" ")):
            if self.error and i == self.tras:
                raise self.error
            yield palabra + " "
        if self.error and self.tras >= len(self.texto.split(" ")):
            raise self.error

    def usage(self):
        return {"model": self.model, "output_tokens": 3}


CUOTA = RuntimeError("groq devolvio 429 (limite del plan gratuito alcanzado)")
NUESTRO = RuntimeError("groq devolvio 400 (invalid_request: campo mal formado)")


# ------------------------------------------------------- que es reintentable


@pytest.mark.parametrize(
    "exc",
    [
        CUOTA,
        RuntimeError("groq devolvio 401 (clave invalida o ausente)"),
        RuntimeError("groq devolvio 404 (el modelo ya no existe)"),
        RuntimeError("503 service unavailable"),
        RuntimeError("gemini devolvio 500"),
        ConnectionError("no se pudo conectar con el proveedor"),
        TimeoutError("timeout"),
    ],
)
def test_los_fallos_del_proveedor_se_relevan(exc):
    assert es_reintentable(exc) is True


@pytest.mark.parametrize(
    "exc",
    [
        TypeError("stream() takes 3 positional arguments"),
        AttributeError("'NoneType' object has no attribute 'model'"),
        KeyError("model"),
    ],
)
def test_los_errores_de_programacion_no_se_relevan(exc):
    """Fallarian igual en el siguiente: relevar solo gasta tiempo."""
    assert es_reintentable(exc) is False


def test_un_eslabon_mal_configurado_no_tumba_la_cadena():
    """Los codigos no son consistentes: modelo inexistente es 404 en Gemini y
    400 en OpenRouter. Distinguir por codigo mataba la cadena."""
    a = Falso("openrouter", "x", error=RuntimeError(
        "openrouter devolvio 400: modelo/inexistente:free is not a valid model ID"))
    b = Falso("mistral", "contesto yo")
    cadena = ChainGenerator([a, b])
    assert "".join(cadena.stream("q", [])) == "contesto yo "
    assert cadena.usage()["fallback_from"] == ["openrouter"]


# --------------------------------------------------------------- la cadena


def test_contesta_el_primero_si_funciona():
    a, b = Falso("groq", "todo bien"), Falso("gemini")
    cadena = ChainGenerator([a, b])
    assert "".join(cadena.stream("q", [])) == "todo bien "
    assert b.llamado is False, "no se molesta al segundo si el primero responde"
    assert cadena.usage()["provider"] == "groq"


def test_releva_al_siguiente_si_el_primero_agota_la_cuota():
    a = Falso("groq", "no llega", error=CUOTA)
    b = Falso("gemini", "contesto yo")
    cadena = ChainGenerator([a, b])
    assert "".join(cadena.stream("q", [])) == "contesto yo "
    assert b.llamado is True
    uso = cadena.usage()
    assert uso["provider"] == "gemini"
    assert uso["fallback_from"] == ["groq"]
    assert "429" in uso["fallback_errors"][0]
    assert cadena.model == "modelo-gemini"


def test_recorre_toda_la_cadena():
    a = Falso("groq", "x", error=CUOTA)
    b = Falso("gemini", "y", error=RuntimeError("503 unavailable"))
    c = Falso("ollama", "el ultimo")
    cadena = ChainGenerator([a, b, c])
    assert "".join(cadena.stream("q", [])) == "el ultimo "
    assert cadena.usage()["fallback_from"] == ["groq", "gemini"]


def test_si_fallan_todos_el_error_cuenta_lo_de_cada_uno():
    """"No obtuve respuesta" no dice si fue cuota, caida o red, ni de quien."""
    from labrag.generation.chain import ProviderChainExhausted

    a = Falso("groq", "x", error=CUOTA)
    b = Falso("gemini", "y", error=RuntimeError("503 high demand"))
    with pytest.raises(ProviderChainExhausted) as fallo:
        list(ChainGenerator([a, b]).stream("q", []))
    mensaje = str(fallo.value)
    assert "groq" in mensaje and "429" in mensaje
    assert "gemini" in mensaje and "503" in mensaje


def test_un_timeout_tambien_releva():
    """Un proveedor lento se abandona: medido, Gemini tarda 13-17 s."""
    a = Falso("groq", "x", error=TimeoutError("gemini no contesto en 45 s"))
    b = Falso("cerebras", "contesto yo")
    cadena = ChainGenerator([a, b])
    assert "".join(cadena.stream("q", [])) == "contesto yo "
    assert cadena.usage()["fallback_from"] == ["groq"]


def test_un_error_de_programacion_no_se_disimula_cambiando_de_proveedor():
    a = Falso("groq", "x", error=TypeError("stream() got an unexpected argument"))
    b = Falso("gemini", "yo lo tapo")
    with pytest.raises(TypeError):
        list(ChainGenerator([a, b]).stream("q", []))
    assert b.llamado is False


def test_un_fallo_a_mitad_de_respuesta_no_se_releva():
    """Coser dos respuestas distintas seria peor que fallar."""
    a = Falso("groq", "empiezo a contestar y me caigo", error=CUOTA, tras=3)
    b = Falso("gemini", "yo lo remato")
    cadena = ChainGenerator([a, b])

    salida = []
    with pytest.raises(RuntimeError, match="429"):
        for trozo in cadena.stream("q", []):
            salida.append(trozo)
    assert "".join(salida) == "empiezo a contestar "
    assert b.llamado is False, "ya habia texto en pantalla: no se puede relevar"


def test_la_cadena_necesita_al_menos_uno():
    with pytest.raises(ValueError):
        ChainGenerator([])


# ------------------------------------------------------------- integracion


def test_un_solo_proveedor_no_envuelve_en_cadena(monkeypatch):
    monkeypatch.setattr(config, "LLM_PROVIDERS", ["ollama"])
    monkeypatch.setattr(config, "LLM_PROVIDER", "ollama")
    gen = generation.get_generator()
    assert gen.provider == "ollama"


def test_health_describe_la_cadena(monkeypatch):
    monkeypatch.setattr(config, "LLM_PROVIDERS", ["ollama", "ollama"])
    monkeypatch.setattr(config, "LLM_PROVIDER", "ollama")
    estado = generation.describe()
    assert estado["chain"] == ["ollama", "ollama"]
    assert estado["fallbacks"] == ["ollama"]


def test_un_proveedor_sin_clave_no_tumba_la_cadena(monkeypatch):
    """Falta la clave de groq pero ollama no la necesita: sigue habiendo LLM."""
    monkeypatch.setattr(config, "LLM_PROVIDERS", ["groq", "ollama"])
    monkeypatch.setattr(config, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(config, "LLM_API_KEY", "")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    estado = generation.describe()
    assert estado["enabled"] is True
    assert estado["provider"] == "ollama", "el que queda usable"


def test_si_ninguno_es_usable_lo_dice(monkeypatch):
    monkeypatch.setattr(config, "LLM_PROVIDERS", ["groq", "openrouter"])
    monkeypatch.setattr(config, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(config, "LLM_API_KEY", "")
    for var in ("GROQ_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    estado = generation.describe()
    assert estado["enabled"] is False
    assert "GROQ_API_KEY" in estado["reason"]
    assert "OPENROUTER_API_KEY" in estado["reason"]


# ------------------------------------------------- resolucion de modelos


def test_llm_model_no_se_hereda_en_una_cadena(monkeypatch):
    """Trampa evitada: el identificador de Groq no significa nada en Gemini."""
    monkeypatch.setattr(config, "LLM_PROVIDERS", ["groq", "gemini"])
    monkeypatch.setattr(config, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(config, "LLM_MODEL", "openai/gpt-oss-120b")
    monkeypatch.delenv("LLM_MODEL_GROQ", raising=False)
    monkeypatch.delenv("LLM_MODEL_GEMINI", raising=False)

    assert config.modelo_de("groq") == config.OPENAI_COMPATIBLE["groq"]["model"]
    assert config.modelo_de("gemini") == config.OPENAI_COMPATIBLE["gemini"]["model"]


def test_con_un_solo_proveedor_llm_model_si_manda(monkeypatch):
    monkeypatch.setattr(config, "LLM_PROVIDERS", ["groq"])
    monkeypatch.setattr(config, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(config, "LLM_MODEL", "un-modelo-concreto")
    monkeypatch.delenv("LLM_MODEL_GROQ", raising=False)
    assert config.modelo_de("groq") == "un-modelo-concreto"


def test_la_variable_por_proveedor_manda_siempre(monkeypatch):
    monkeypatch.setattr(config, "LLM_PROVIDERS", ["groq", "gemini"])
    monkeypatch.setenv("LLM_MODEL_GEMINI", "gemini-3.5-flash")
    assert config.modelo_de("gemini") == "gemini-3.5-flash"


def test_los_presets_no_apuntan_a_modelos_con_version_fija_en_gemini():
    """Un identificador con número caduca; el alias no (gemini-2.0-flash murió)."""
    assert "latest" in config.OPENAI_COMPATIBLE["gemini"]["model"]


@pytest.mark.parametrize("campo", ["modelo", "url", "clave"])
def test_ningun_campo_del_principal_se_cuela_en_el_relevo(campo, monkeypatch):
    """El fallo que costó encontrar: Gemini recibía el modelo y la URL de Groq.

    Con cadena, las variables globales no se aplican a NINGÚN proveedor: cada
    uno usa su preset o su variable propia.
    """
    monkeypatch.setattr(config, "LLM_PROVIDERS", ["groq", "gemini"])
    monkeypatch.setattr(config, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(config, "LLM_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(config, "LLM_BASE_URL", "https://api.groq.com/openai/v1")
    monkeypatch.setattr(config, "LLM_API_KEY", "gsk_la_de_groq")
    for var in ("LLM_MODEL_GEMINI", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    esperado = config.OPENAI_COMPATIBLE["gemini"]
    obtenido = {
        "modelo": config.modelo_de("gemini"),
        "url": config.base_url_de("gemini"),
        "clave": config.clave_de("gemini"),
    }[campo]
    prohibido = {
        "modelo": "openai/gpt-oss-120b",
        "url": "https://api.groq.com/openai/v1",
        "clave": "gsk_la_de_groq",
    }[campo]
    assert obtenido != prohibido, f"el {campo} de Groq se ha colado en Gemini"
    if campo == "modelo":
        assert obtenido == esperado["model"]
    if campo == "url":
        assert obtenido == esperado["base_url"]
    if campo == "clave":
        assert obtenido == "", "sin GEMINI_API_KEY no hay clave que usar"


def test_con_un_solo_proveedor_las_globales_si_valen(monkeypatch):
    """Es el caso normal: LLM_BASE_URL para un proveedor no listado."""
    monkeypatch.setattr(config, "LLM_PROVIDERS", ["openai_compatible"])
    monkeypatch.setattr(config, "LLM_PROVIDER", "openai_compatible")
    monkeypatch.setattr(config, "LLM_BASE_URL", "https://mi-proveedor/v1")
    monkeypatch.setattr(config, "LLM_API_KEY", "mi-clave")
    monkeypatch.setattr(config, "LLM_MODEL", "mi-modelo")
    assert config.base_url_de("openai_compatible") == "https://mi-proveedor/v1"
    assert config.clave_de("openai_compatible") == "mi-clave"
    assert config.modelo_de("openai_compatible") == "mi-modelo"
