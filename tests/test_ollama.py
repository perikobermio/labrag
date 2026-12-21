"""Tests del backend de Ollama contra un servidor de mentirijillas.

No hay Ollama en la maquina de desarrollo, asi que se levanta un servidor que
habla su protocolo documentado (/api/chat con stream=true, una linea JSON por
trozo). Verifica el troceado, el consumo y que el prompt anclado llega igual
que con Claude: es el camino que se usara en el NAS.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from labrag import config
from labrag.generation.ollama_backend import OllamaGenerator

RECIBIDO: dict = {}


class Falso(BaseHTTPRequestHandler):
    trozos = ["Deben ", "avisarte ", "con 48 horas ", "[1]."]

    def do_POST(self):
        cuerpo = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path != "/api/chat":
            self.send_error(404)
            return
        RECIBIDO.clear()
        RECIBIDO.update(json.loads(cuerpo))
        RECIBIDO["path"] = self.path

        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        for trozo in self.trozos:
            self.wfile.write(
                json.dumps({"message": {"content": trozo}, "done": False}).encode()
                + b"\n"
            )
            self.wfile.flush()
        self.wfile.write(
            json.dumps(
                {
                    "model": "qwen3:4b",
                    "message": {"content": ""},
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 812,
                    "eval_count": 24,
                }
            ).encode()
            + b"\n"
        )

    def log_message(self, *_):
        pass


@pytest.fixture
def ollama_falso():
    servidor = HTTPServer(("127.0.0.1", 0), Falso)
    hilo = threading.Thread(target=servidor.serve_forever, daemon=True)
    hilo.start()
    yield f"http://127.0.0.1:{servidor.server_port}"
    servidor.shutdown()


def test_stream_trocea_y_registra_consumo(ollama_falso, monkeypatch):
    from labrag.generation.base import SYSTEM_PROMPT
    from tests.test_generation import HITS

    monkeypatch.setattr(config, "LLM_MAX_TOKENS", 500)
    gen = OllamaGenerator(model="qwen3:4b", base_url=ollama_falso)

    trozos = list(gen.stream("¿cuánto preaviso?", HITS))
    assert "".join(trozos) == "Deben avisarte con 48 horas [1]."
    assert len(trozos) == 4, "el texto llega incremental, no de golpe"

    assert gen.usage() == {
        "input_tokens": 812,
        "output_tokens": 24,
        "model": "qwen3:4b",
        "stop_reason": "stop",
    }

    # lo que se le mando: mismo prompt anclado que a Claude
    assert RECIBIDO["path"] == "/api/chat"
    assert RECIBIDO["model"] == "qwen3:4b"
    assert RECIBIDO["stream"] is True
    assert RECIBIDO["options"]["temperature"] == 0.1
    assert RECIBIDO["options"]["num_predict"] == 500
    # los tres ajustes que evitan sorpresas en el NAS
    assert RECIBIDO["options"]["num_ctx"] == config.OLLAMA_NUM_CTX
    assert RECIBIDO["keep_alive"] == config.OLLAMA_KEEP_ALIVE
    assert RECIBIDO["think"] is False, "razonar en CPU aqui no aporta"
    assert RECIBIDO["messages"][0] == {"role": "system", "content": SYSTEM_PROMPT}
    assert "[1] convenio · Articulo 34 · 1. or." in RECIBIDO["messages"][1]["content"]
    assert "Pregunta: ¿cuánto preaviso?" in RECIBIDO["messages"][1]["content"]


def test_error_http_no_pasa_desapercibido(ollama_falso, monkeypatch):
    import httpx

    from tests.test_generation import HITS

    gen = OllamaGenerator(model="qwen3:4b", base_url=ollama_falso + "/inexistente")
    with pytest.raises(httpx.HTTPStatusError):
        list(gen.stream("da igual", HITS))


def test_avisa_si_el_prompt_no_cabe_en_la_ventana(ollama_falso, monkeypatch, caplog):
    """Ollama trunca en silencio: al menos que quede en el log."""
    from labrag.retrieval.base import Hit

    monkeypatch.setattr(config, "OLLAMA_NUM_CTX", 512)
    gordo = Hit(
        chunk_id=1, document_id=1, title="convenio", doc_type=None,
        heading_path="Articulo 1", page_from=1, page_to=1, paginated=True,
        content="palabra " * 2000, snippet="", score=1.0, matched_by="tsquery",
    )
    gen = OllamaGenerator(model="qwen3:4b", base_url=ollama_falso)
    with caplog.at_level("WARNING"):
        list(gen.stream("¿y esto?", [gordo]))
    assert "truncara en silencio" in caplog.text


def test_no_avisa_cuando_cabe(ollama_falso, monkeypatch, caplog):
    from tests.test_generation import HITS

    monkeypatch.setattr(config, "OLLAMA_NUM_CTX", 8192)
    monkeypatch.setattr(config, "LLM_MAX_TOKENS", 500)
    gen = OllamaGenerator(model="qwen3:4b", base_url=ollama_falso)
    with caplog.at_level("WARNING"):
        list(gen.stream("¿cuánto preaviso?", HITS))
    assert "truncara" not in caplog.text
