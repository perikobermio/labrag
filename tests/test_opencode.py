"""Tests del backend de OpenCode Go.

Contra un servidor de mentirijillas que habla su protocolo (el de OpenAI): SSE
con `data: {...}` y `data: [DONE]`. Cubre el camino que se usa en produccion
sin gastar cuota de la suscripcion.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest

from labrag import config, generation
from labrag.generation.opencode import MissingCredentials, OpenCodeGenerator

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
            evento({"model": "deepseek-v4.1-flash",
                    "choices": [{"delta": {"content": trozo}, "finish_reason": None}]})
        evento({"model": "deepseek-v4.1-flash",
                "choices": [{"delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1502, "completion_tokens": 21}})
        self.wfile.write(b"data: [DONE]\n\n")

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(
            {"data": [{"id": "deepseek-v4.1-flash"}, {"id": "kimi-k2.5"}]}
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
    return OpenCodeGenerator(
        model="deepseek-v4.1-flash", base_url=servidor, api_key="clave-de-prueba"
    )


def test_stream_y_consumo(gen):
    from tests.test_generation import HITS
    from labrag.generation.base import SYSTEM_PROMPT

    trozos = list(gen.stream("¿cuánto preaviso?", HITS))
    assert "".join(trozos) == "Deben avisarte con 15 días [1]."
    assert len(trozos) == 4, "llega incremental"
    assert gen.usage() == {
        "input_tokens": 1502, "output_tokens": 21,
        "model": "deepseek-v4.1-flash", "stop_reason": "stop",
    }

    assert RECIBIDO["path"] == "/chat/completions"
    assert RECIBIDO["stream"] is True
    assert RECIBIDO["stream_options"] == {"include_usage": True}
    assert RECIBIDO["temperature"] == 0.1
    assert RECIBIDO["messages"][0] == {"role": "system", "content": SYSTEM_PROMPT}
    assert "[1] convenio · Articulo 34 · 1. or." in RECIBIDO["messages"][1]["content"]
    assert CABECERAS["authorization"] == "Bearer clave-de-prueba"


def test_limite_de_uso_se_explica(gen):
    from tests.test_generation import HITS

    Falso.estado = 429
    with pytest.raises(httpx.HTTPStatusError, match="limite de uso"):
        list(gen.stream("q", HITS))


def test_prompt_demasiado_grande_sugiere_bajar_top_k(gen):
    from tests.test_generation import HITS

    Falso.estado = 413
    with pytest.raises(httpx.HTTPStatusError, match="baja LLM_TOP_K"):
        list(gen.stream("q", HITS))


def test_lista_de_modelos_disponibles(gen):
    assert gen.modelos() == ["deepseek-v4.1-flash", "kimi-k2.5"]


def test_sin_clave_no_se_construye(servidor):
    with pytest.raises(MissingCredentials, match="OPENCODE_API_KEY"):
        OpenCodeGenerator(model="x", base_url=servidor, api_key="")


def test_por_defecto_apunta_a_opencode_go():
    assert config.OPENCODE_BASE_URL == "https://opencode.ai/inference/go/v1"
    assert config.OPENCODE_DEFAULT_MODEL


def test_la_fabrica_dice_que_falta_la_clave(monkeypatch):
    monkeypatch.setattr(config, "LLM_PROVIDER", "opencode")
    monkeypatch.setattr(config, "LLM_API_KEY", "")
    estado = generation.describe()
    assert estado["enabled"] is False
    assert "OPENCODE_API_KEY" in estado["reason"], "debe decir QUÉ falta"


def test_la_fabrica_construye_opencode(monkeypatch):
    monkeypatch.setattr(config, "LLM_PROVIDER", "opencode")
    monkeypatch.setattr(config, "LLM_API_KEY", "k")
    monkeypatch.setattr(config, "LLM_MODEL", "deepseek-v4.1-flash")
    assert generation.describe() == {
        "enabled": True, "provider": "opencode", "model": "deepseek-v4.1-flash"
    }


def test_el_fallo_de_tls_por_proxy_se_explica():
    """En una red con proxy que intercepta TLS el error debe ser accionable."""
    from labrag.generation.opencode import explicar_conexion

    mensaje = explicar_conexion(
        Exception("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
    )
    assert "SSL_CERT_FILE" in mensaje
    assert "proxy corporativo" in mensaje


def test_error_de_conexion_llega_como_tal(gen, monkeypatch):
    from tests.test_generation import HITS

    g = OpenCodeGenerator(model="x", base_url="http://127.0.0.1:1", api_key="k")
    with pytest.raises(ConnectionError, match="no se pudo conectar"):
        list(g.stream("q", HITS))


def test_el_mensaje_del_proveedor_no_se_pierde(servidor, monkeypatch):
    """Si `message` viene en la raíz y no dentro de `error`, no se pierde."""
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
        g = OpenCodeGenerator(
            model="x", base_url=f"http://127.0.0.1:{srv.server_port}", api_key="k"
        )
        with pytest.raises(httpx.HTTPStatusError) as fallo:
            list(g.stream("q", HITS))
    finally:
        srv.shutdown()
    mensaje = str(fallo.value)
    assert "402" in mensaje
    assert "suscripcion no esta activa" in mensaje
    assert "billing tab" in mensaje, "el texto del proveedor debe llegar entero"


def test_opencode_manda_sesion_estable_por_conversacion():
    """OpenCode Go da MissingSessionID sin x-opencode-session."""
    from labrag.generation.base import Turno

    gen = OpenCodeGenerator(model="x", base_url="http://127.0.0.1:1", api_key="k")
    primera = gen._sesion("¿cuántos días de vacaciones?", [])
    segunda = gen._sesion(
        "¿y si entro a mitad de año?", [Turno("¿cuántos días de vacaciones?", "22")]
    )
    assert primera == segunda, "toda la conversacion debe ir en la misma sesion"
    assert gen._sesion("otra pregunta", []) != primera

    cabeceras = gen._headers(primera)
    assert cabeceras["x-opencode-session"] == primera
    assert cabeceras["User-Agent"].startswith("labrag")
