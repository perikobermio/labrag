"""Tests del backend compatible con OpenAI (Groq, OpenRouter, Gemini...).

Contra un servidor de mentirijillas que habla su protocolo: SSE con
`data: {...}` y `data: [DONE]`. Cubre el camino que se va a usar en produccion
sin gastar cuota de ningun plan gratuito.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest

from labrag import config, generation
from labrag.generation.openai_compatible import (
    MissingCredentials,
    OpenAICompatibleGenerator,
)

RECIBIDO: dict = {}
CABECERAS: dict = {}


class Falso(BaseHTTPRequestHandler):
    trozos = ["Deben ", "avisarte ", "con 15 días ", "[1]."]
    estado = 200

    def do_POST(self):
        cuerpo = self.rfile.read(int(self.headers["Content-Length"]))
        RECIBIDO.clear(); RECIBIDO.update(json.loads(cuerpo)); RECIBIDO["path"] = self.path
        CABECERAS.clear(); CABECERAS.update({k.lower(): v for k, v in self.headers.items()})

        if self.estado >= 400:
            self.send_response(self.estado)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": {"message": "cuota agotada"}}).encode())
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def evento(datos):
            self.wfile.write(b"data: " + json.dumps(datos).encode() + b"\n\n")
            self.wfile.flush()

        for trozo in self.trozos:
            evento({"model": "llama-3.3-70b-versatile",
                    "choices": [{"delta": {"content": trozo}, "finish_reason": None}]})
        evento({"model": "llama-3.3-70b-versatile",
                "choices": [{"delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1502, "completion_tokens": 21}})
        self.wfile.write(b"data: [DONE]\n\n")

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(
            {"data": [{"id": "llama-3.3-70b-versatile"}, {"id": "llama-3.1-8b-instant"}]}
        ).encode())

    def log_message(self, *_):
        pass


@pytest.fixture(autouse=True)
def sin_proxy(monkeypatch):
    """El entorno tiene proxy configurado y devolveria 403 para 127.0.0.1.

    En produccion NO se desactiva: un proveedor remoto puede necesitar el
    proxy corporativo. Se desactiva solo aqui.
    """
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setenv("NO_PROXY", "*")


@pytest.fixture
def servidor():
    Falso.estado = 200
    srv = HTTPServer(("127.0.0.1", 0), Falso)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture
def gen(servidor):
    return OpenAICompatibleGenerator(
        model="llama-3.3-70b-versatile", base_url=servidor,
        api_key="clave-de-prueba", provider="groq",
    )


def test_stream_y_consumo(gen):
    from tests.test_generation import HITS
    from labrag.generation.base import SYSTEM_PROMPT

    trozos = list(gen.stream("¿cuánto preaviso?", HITS))
    assert "".join(trozos) == "Deben avisarte con 15 días [1]."
    assert len(trozos) == 4, "llega incremental"
    assert gen.usage() == {
        "input_tokens": 1502, "output_tokens": 21,
        "model": "llama-3.3-70b-versatile", "stop_reason": "stop",
    }

    assert RECIBIDO["path"] == "/chat/completions"
    assert RECIBIDO["stream"] is True
    assert RECIBIDO["stream_options"] == {"include_usage": True}
    assert RECIBIDO["temperature"] == 0.1
    assert RECIBIDO["messages"][0] == {"role": "system", "content": SYSTEM_PROMPT}
    assert "[1] convenio · Articulo 34 · 1. or." in RECIBIDO["messages"][1]["content"]
    assert CABECERAS["authorization"] == "Bearer clave-de-prueba"


def test_openrouter_manda_cabeceras_de_atribucion(servidor):
    from tests.test_generation import HITS

    g = OpenAICompatibleGenerator(
        model="x", base_url=servidor, api_key="k", provider="openrouter"
    )
    list(g.stream("q", HITS))
    assert CABECERAS["x-title"] == "labrag"
    assert "http-referer" in CABECERAS


def test_error_del_plan_gratuito_se_explica(gen):
    from tests.test_generation import HITS

    Falso.estado = 429
    with pytest.raises(httpx.HTTPStatusError, match="limite del plan gratuito"):
        list(gen.stream("q", HITS))


def test_prompt_demasiado_grande_sugiere_bajar_top_k(gen):
    from tests.test_generation import HITS

    Falso.estado = 413
    with pytest.raises(httpx.HTTPStatusError, match="baja LLM_TOP_K"):
        list(gen.stream("q", HITS))


def test_lista_de_modelos_disponibles(gen):
    assert gen.modelos() == ["llama-3.1-8b-instant", "llama-3.3-70b-versatile"]


def test_sin_clave_no_se_construye(monkeypatch, servidor):
    monkeypatch.setattr(config, "LLM_API_KEY", "")
    with pytest.raises(MissingCredentials, match="GROQ_API_KEY"):
        OpenAICompatibleGenerator(
            model="x", base_url=servidor, api_key="", provider="groq"
        )


@pytest.mark.parametrize("proveedor", ["groq", "openrouter", "cerebras", "gemini", "mistral", "opencode"])
def test_todos_los_presets_traen_url_y_modelo(proveedor):
    preset = config.OPENAI_COMPATIBLE[proveedor]
    assert preset["base_url"].startswith("https://")
    assert preset["model"] and preset["key_env"]


def test_la_fabrica_reconoce_los_proveedores_gratuitos(monkeypatch):
    monkeypatch.setattr(config, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(config, "LLM_PROVIDERS", ["groq"])
    monkeypatch.setattr(config, "LLM_API_KEY", "")
    monkeypatch.setattr(config, "LLM_BASE_URL", "")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    estado = generation.describe()
    assert estado["enabled"] is False
    assert "GROQ_API_KEY" in estado["reason"], "debe decir QUÉ falta"
    assert "groq" in generation.PROVIDERS


def test_el_fallo_de_tls_por_proxy_se_explica():
    """En una red con proxy que intercepta TLS el error debe ser accionable."""
    from labrag.generation.openai_compatible import explicar_conexion

    mensaje = explicar_conexion(
        Exception("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
    )
    assert "SSL_CERT_FILE" in mensaje
    assert "proxy corporativo" in mensaje


def test_error_de_conexion_llega_como_tal(gen, monkeypatch):
    from tests.test_generation import HITS

    g = OpenAICompatibleGenerator(
        model="x", base_url="http://127.0.0.1:1", api_key="k", provider="groq"
    )
    with pytest.raises(ConnectionError, match="no se pudo conectar"):
        list(g.stream("q", HITS))


def test_el_mensaje_del_proveedor_no_se_pierde(servidor, monkeypatch):
    """Cerebras pone `message` en la raíz, no dentro de `error`: se perdía."""
    import json as _json

    class Raiz(Falso):
        estado = 402

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(402)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                _json.dumps({"message": "Payment required. Visit your billing tab.",
                             "code": "payment_required"}).encode()
            )

    import threading
    from http.server import HTTPServer

    from tests.test_generation import HITS

    srv = HTTPServer(("127.0.0.1", 0), Raiz)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        g = OpenAICompatibleGenerator(
            model="gpt-oss-120b", base_url=f"http://127.0.0.1:{srv.server_port}",
            api_key="k", provider="cerebras",
        )
        with pytest.raises(httpx.HTTPStatusError) as fallo:
            list(g.stream("q", HITS))
    finally:
        srv.shutdown()
    mensaje = str(fallo.value)
    assert "402" in mensaje
    assert "facturacion activada" in mensaje
    assert "billing tab" in mensaje, "el texto del proveedor debe llegar entero"


def test_a_openrouter_se_le_pide_que_no_vuelque_su_razonamiento(servidor):
    """Visto en producción: nemotron respondía con su propio razonamiento."""
    from tests.test_generation import HITS

    g = OpenAICompatibleGenerator(
        model="nvidia/nemotron-3-super-120b-a12b:free", base_url=servidor,
        api_key="k", provider="openrouter",
    )
    list(g.stream("q", HITS))
    assert RECIBIDO["reasoning"] == {"exclude": True}


def test_a_los_demas_no_se_les_manda_ese_campo(servidor):
    """Groq y Mistral podrían rechazar un campo que no conocen."""
    from tests.test_generation import HITS

    for proveedor in ("groq", "mistral", "cerebras"):
        g = OpenAICompatibleGenerator(
            model="x", base_url=servidor, api_key="k", provider=proveedor
        )
        list(g.stream("q", HITS))
        assert "reasoning" not in RECIBIDO, proveedor


def test_opencode_manda_sesion_estable_por_conversacion():
    """OpenCode Go da MissingSessionID sin x-opencode-session."""
    from labrag.generation.base import Turno

    gen = OpenAICompatibleGenerator(
        model="x", base_url="http://127.0.0.1:1", api_key="k", provider="opencode"
    )
    primera = gen._sesion("¿cuántos días de vacaciones?", [])
    segunda = gen._sesion(
        "¿y si entro a mitad de año?", [Turno("¿cuántos días de vacaciones?", "22")]
    )
    assert primera == segunda, "toda la conversacion debe ir en la misma sesion"
    assert gen._sesion("otra pregunta", []) != primera

    cabeceras = gen._headers(primera)
    assert cabeceras["x-opencode-session"] == primera
    assert cabeceras["User-Agent"].startswith("labrag")


def test_otros_proveedores_no_reciben_cabeceras_de_opencode():
    gen = OpenAICompatibleGenerator(
        model="x", base_url="http://127.0.0.1:1", api_key="k", provider="groq"
    )
    cabeceras = gen._headers("labrag-abc")
    assert "x-opencode-session" not in cabeceras
