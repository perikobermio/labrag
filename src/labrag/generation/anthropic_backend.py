"""Generacion con Claude (API de Anthropic).

Es el proveedor de arranque: sin montar nada, con calidad alta, para poder
juzgar si la parte de recuperacion sirve. Cuando el NAS tenga su modelo local,
se cambia `LLM_PROVIDER=ollama` y esta clase deja de usarse.
"""
from __future__ import annotations

import logging
from collections.abc import Iterator

import anthropic

from .. import config
from ..retrieval.base import Hit
from .base import SYSTEM_PROMPT, Turno, build_user_prompt, recortar_historial

log = logging.getLogger("labrag.llm.anthropic")


class MissingCredentials(Exception):
    """Ni clave de API ni perfil de sesion."""

# Fallback de servidor: si un clasificador de seguridad rechaza la peticion,
# la API la reintenta sola en otro modelo en la misma llamada.
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicGenerator:
    provider = "anthropic"

    def __init__(self, model: str | None = None):
        # El cliente sin argumentos resuelve las credenciales del entorno
        # (ANTHROPIC_API_KEY o perfil de `ant auth login`).
        self.client = anthropic.Anthropic()
        # El SDK no valida credenciales al construirse: sin esta comprobacion
        # /health diria que la generacion esta lista y fallaria en la primera
        # consulta, que es peor que decir la verdad desde el principio.
        if not (
            self.client.api_key
            or self.client.auth_token
            or self.client.custom_auth
            or self.client._token_cache
        ):
            raise MissingCredentials(
                "no hay credenciales de Anthropic: exporta ANTHROPIC_API_KEY o "
                "ponla en el .env"
            )
        self.model = model or config.LLM_MODEL or "claude-opus-5"
        self._usage: dict = {}
        # Se desactiva solo si la API rechaza el beta, para no repetir el
        # error en cada consulta.
        self._fallbacks = True

    def _params(self, question: str, hits: list[Hit], history=None) -> dict:
        mensajes = []
        for turno in recortar_historial(history):
            mensajes.append({"role": "user", "content": turno.pregunta})
            mensajes.append({"role": "assistant", "content": turno.respuesta})
        mensajes.append({"role": "user", "content": build_user_prompt(question, hits)})
        return {
            "model": self.model,
            "max_tokens": config.LLM_MAX_TOKENS,
            "system": SYSTEM_PROMPT,
            # Redactar sobre fragmentos ya recuperados no necesita razonamiento
            # profundo; "low" es mas rapido y mas barato.
            "output_config": {"effort": config.LLM_EFFORT},
            "messages": mensajes,
        }

    def stream(
        self, question: str, hits: list[Hit], history: list[Turno] | None = None
    ) -> Iterator[str]:
        params = self._params(question, hits, history)
        try:
            if self._fallbacks:
                yield from self._stream_con_fallbacks(params)
            else:
                yield from self._stream_simple(params)
        except anthropic.BadRequestError as exc:
            # Si el beta de fallbacks no esta disponible en esta cuenta, se
            # sigue sin el en lugar de dejar la app sin generacion.
            if self._fallbacks and "fallback" in str(exc).lower():
                log.warning("fallbacks no disponibles (%s); se continua sin ellos", exc)
                self._fallbacks = False
                yield from self._stream_simple(params)
            else:
                raise

    def _stream_con_fallbacks(self, params: dict) -> Iterator[str]:
        with self.client.beta.messages.stream(
            **params, betas=[_FALLBACK_BETA], fallbacks="default"
        ) as stream:
            yield from stream.text_stream
            self._registrar(stream.get_final_message())

    def _stream_simple(self, params: dict) -> Iterator[str]:
        with self.client.messages.stream(**params) as stream:
            yield from stream.text_stream
            self._registrar(stream.get_final_message())

    def _registrar(self, mensaje) -> None:
        uso = getattr(mensaje, "usage", None)
        self._usage = {
            "input_tokens": getattr(uso, "input_tokens", None),
            "output_tokens": getattr(uso, "output_tokens", None),
            "model": getattr(mensaje, "model", self.model),
            "stop_reason": getattr(mensaje, "stop_reason", None),
        }
        if self._usage["stop_reason"] == "refusal":
            log.warning("la peticion fue rechazada por el modelo")

    def usage(self) -> dict:
        return dict(self._usage)
