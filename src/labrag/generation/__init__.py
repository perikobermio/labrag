"""Fabrica del generador: OpenCode Go, o ninguno (modo busqueda)."""
from __future__ import annotations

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


class GeneratorUnavailable(Exception):
    """No hay generacion configurada, o no se puede inicializar."""


def get_generator() -> Generator:
    """El generador configurado."""
    proveedor = config.LLM_PROVIDER
    if proveedor in ("", "none", "off"):
        raise GeneratorUnavailable(
            "no hay LLM configurada (LLM_PROVIDER=none): la aplicacion "
            "funciona en modo busqueda"
        )
    if proveedor != "opencode":
        raise GeneratorUnavailable(
            f"LLM_PROVIDER desconocido: {proveedor!r}; opciones: opencode, none"
        )

    from .opencode import OpenCodeGenerator

    try:
        return OpenCodeGenerator()
    except Exception as exc:
        raise GeneratorUnavailable(str(exc)) from exc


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
