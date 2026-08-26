"""Fabrica de generadores. Cambiar de proveedor es cambiar LLM_PROVIDER."""
from __future__ import annotations

import logging

from .. import config
from .base import (
    Answer,
    Citation,
    Generator,
    Turno,
    normalize_markers,
    recortar_historial,
    resolve_citations,
)

log = logging.getLogger("labrag.llm")

PROVIDERS = ("anthropic", "ollama", *config.OPENAI_COMPATIBLE)


class GeneratorUnavailable(Exception):
    """No hay generacion configurada, o no se puede inicializar."""


def get_generator() -> Generator:
    """Devuelve el generador configurado. Lanza si no hay ninguno usable."""
    proveedor = config.LLM_PROVIDER

    if proveedor in ("", "none", "off"):
        raise GeneratorUnavailable(
            "no hay LLM configurada (LLM_PROVIDER=none): la aplicacion "
            "funciona en modo busqueda"
        )

    if proveedor == "anthropic":
        from .anthropic_backend import AnthropicGenerator

        try:
            return AnthropicGenerator()
        except Exception as exc:  # falta de credenciales, tipicamente
            raise GeneratorUnavailable(
                f"no se pudo inicializar Claude: {exc}. ¿Falta ANTHROPIC_API_KEY "
                f"en el .env?"
            ) from exc

    if proveedor == "ollama":
        from .ollama_backend import OllamaGenerator

        return OllamaGenerator()

    if proveedor in config.OPENAI_COMPATIBLE:
        from .openai_compatible import OpenAICompatibleGenerator

        try:
            return OpenAICompatibleGenerator()
        except Exception as exc:
            raise GeneratorUnavailable(str(exc)) from exc

    raise GeneratorUnavailable(
        f"LLM_PROVIDER desconocido: {proveedor!r}; opciones: {', '.join(PROVIDERS)}, none"
    )


def describe() -> dict:
    """Estado de la generacion, para /health y para el frontend."""
    try:
        gen = get_generator()
    except GeneratorUnavailable as exc:
        return {"enabled": False, "provider": config.LLM_PROVIDER, "reason": str(exc)}
    return {"enabled": True, "provider": gen.provider, "model": gen.model}


__all__ = [
    "Answer",
    "Citation",
    "Generator",
    "GeneratorUnavailable",
    "describe",
    "get_generator",
    "Turno",
    "normalize_markers",
    "recortar_historial",
    "resolve_citations",
]
