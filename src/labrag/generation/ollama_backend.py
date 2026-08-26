"""Generacion con un modelo local via Ollama: el destino en el NAS.

No se ha podido ejecutar en la maquina de desarrollo (no hay Ollama instalado).
Se ajusta a la API documentada de /api/chat con stream=true, que devuelve una
linea JSON por token.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Iterator

import httpx

from .. import config
from ..retrieval.base import Hit
from .base import SYSTEM_PROMPT, Turno, build_user_prompt, recortar_historial

log = logging.getLogger("labrag.llm.ollama")


class OllamaGenerator:
    provider = "ollama"

    def __init__(self, model: str | None = None, base_url: str | None = None):
        self.model = model or config.LLM_MODEL or "qwen3:4b"
        self.base_url = (base_url or config.OLLAMA_URL).rstrip("/")
        self._usage: dict = {}

    def stream(
        self, question: str, hits: list[Hit], history: list[Turno] | None = None
    ) -> Iterator[str]:
        prompt = build_user_prompt(question, hits)
        mensajes = [{"role": "system", "content": SYSTEM_PROMPT}]
        for turno in recortar_historial(history):
            mensajes.append({"role": "user", "content": turno.pregunta})
            mensajes.append({"role": "assistant", "content": turno.respuesta})
        mensajes.append({"role": "user", "content": prompt})
        cuerpo = {
            "model": self.model,
            "stream": True,
            "keep_alive": config.OLLAMA_KEEP_ALIVE,
            # Los modelos pensantes (qwen3) gastarian tokens de CPU razonando
            # sobre fragmentos que ya estan elegidos.
            "think": config.OLLAMA_THINK,
            "messages": mensajes,
            "options": {
                # Temperatura baja: se quiere fidelidad al texto, no creatividad.
                "temperature": 0.1,
                "num_predict": config.LLM_MAX_TOKENS,
                "num_ctx": config.OLLAMA_NUM_CTX,
            },
        }
        self._avisar_si_no_cabe(prompt)
        # En CPU el primer token puede tardar bastante: sin timeout generoso
        # la consulta se corta sola.
        # trust_env=False: Ollama vive en la misma maquina (o en la LAN del
        # NAS) y un proxy heredado del entorno la interceptaria — sintoma
        # tipico, un 403 inexplicable.
        with httpx.Client(
            timeout=httpx.Timeout(600.0, connect=10.0), trust_env=False
        ) as cliente:
            with cliente.stream("POST", f"{self.base_url}/api/chat", json=cuerpo) as res:
                res.raise_for_status()
                for linea in res.iter_lines():
                    if not linea:
                        continue
                    dato = json.loads(linea)
                    if trozo := dato.get("message", {}).get("content"):
                        yield trozo
                    if dato.get("done"):
                        self._usage = {
                            "input_tokens": dato.get("prompt_eval_count"),
                            "output_tokens": dato.get("eval_count"),
                            "model": dato.get("model", self.model),
                            "stop_reason": dato.get("done_reason"),
                        }

    def _avisar_si_no_cabe(self, prompt: str) -> None:
        """Avisa si el prompt se acerca a la ventana de contexto.

        Ollama trunca sin decir nada, asi que un prompt demasiado largo se
        traduce en fragmentos que el modelo nunca ve. Mas vale un WARNING en
        el log que una respuesta incompleta sin explicacion.
        """
        # ~4 caracteres por token en castellano; suficiente para una alarma.
        estimados = (len(prompt) + len(SYSTEM_PROMPT)) // 4 + config.LLM_MAX_TOKENS
        if estimados > config.OLLAMA_NUM_CTX:
            log.warning(
                "el prompt (~%s tokens con la respuesta) no cabe en num_ctx=%s: "
                "Ollama truncara en silencio. Sube OLLAMA_NUM_CTX o baja "
                "LLM_TOP_K/LLM_MAX_TOKENS",
                estimados,
                config.OLLAMA_NUM_CTX,
            )

    def usage(self) -> dict:
        return dict(self._usage)
