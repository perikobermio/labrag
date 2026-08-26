"""Fabrica de generadores. Cambiar de proveedor es cambiar LLM_PROVIDER."""
from __future__ import annotations

import logging

from .. import config
from .chain import (  # noqa: F401
    ChainGenerator,
    ProviderChainExhausted,
    es_reintentable,
)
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


def _construir_uno(proveedor: str) -> Generator:
    """Un generador concreto, con el modelo que le corresponde."""
    modelo = config.modelo_de(proveedor)

    if proveedor == "anthropic":
        from .anthropic_backend import AnthropicGenerator

        return AnthropicGenerator(model=modelo)

    if proveedor == "ollama":
        from .ollama_backend import OllamaGenerator

        return OllamaGenerator(model=modelo)

    if proveedor in config.OPENAI_COMPATIBLE:
        from .openai_compatible import OpenAICompatibleGenerator

        return OpenAICompatibleGenerator(model=modelo, provider=proveedor)

    raise GeneratorUnavailable(
        f"LLM_PROVIDER desconocido: {proveedor!r}; opciones: "
        f"{', '.join(PROVIDERS)}, none"
    )


def get_generator() -> Generator:
    """El generador configurado. Con varios proveedores, una cadena de relevo."""
    proveedores = [p for p in config.LLM_PROVIDERS if p not in ("", "none", "off")]
    if not proveedores:
        raise GeneratorUnavailable(
            "no hay LLM configurada (LLM_PROVIDER=none): la aplicacion "
            "funciona en modo busqueda"
        )

    generadores, nombres, problemas = [], [], []
    for proveedor in proveedores:
        try:
            generadores.append(_construir_uno(proveedor))
            nombres.append(proveedor)
        except GeneratorUnavailable:
            raise
        except Exception as exc:
            # Un proveedor sin clave no tumba la cadena: se anota y se sigue.
            # Solo es un problema si no queda ninguno.
            problemas.append(f"{proveedor}: {exc}")
            log.warning("%s no disponible: %s", proveedor, exc)

    if not generadores:
        raise GeneratorUnavailable("; ".join(problemas) or "ningun proveedor disponible")

    if len(generadores) == 1:
        return generadores[0]

    from .chain import ChainGenerator

    return ChainGenerator(generadores, nombres)


def describe() -> dict:
    """Estado de la generacion, para /health y para el frontend."""
    try:
        gen = get_generator()
    except GeneratorUnavailable as exc:
        return {
            "enabled": False,
            "provider": config.LLM_PROVIDER,
            "chain": config.LLM_PROVIDERS,
            "reason": str(exc),
        }
    estado = {"enabled": True, "provider": gen.provider, "model": gen.model}
    if cadena := getattr(gen, "nombres", None):
        # Con cadena interesa saber quien es el principal y quien el relevo.
        estado["chain"] = cadena
        estado["provider"] = cadena[0]
        estado["fallbacks"] = cadena[1:]
    return estado


__all__ = [
    "Answer",
    "ChainGenerator",
    "ProviderChainExhausted",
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
