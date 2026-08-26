"""Cadena de proveedores: si uno falla, contesta el siguiente.

Para que sirva de algo hay que ser preciso con QUE es un fallo y CUANDO se
puede relevar:

- **Solo antes del primer token.** Si un proveedor se cae despues de escribir
  medio parrafo, cambiar de modelo produciria un texto cosido de dos respuestas
  distintas. En ese caso el error se propaga, como sin cadena.
- **Se releva ante cualquier fallo del proveedor**: cuota (429), clave caducada
  (401/403), modelo retirado (404), peticion rechazada por ese proveedor (400),
  caidas (5xx), red, timeouts. Los codigos no son consistentes entre
  proveedores —un modelo inexistente es 404 en Gemini y 400 en OpenRouter— asi
  que distinguir por codigo hacia que un eslabon mal configurado tumbase toda
  la cadena, que es justo lo contrario de para lo que existe.
- **No se releva un error de programacion nuestro** (TypeError y companiia):
  fallaria identico en todos y relevarlo solo gasta tiempo.
- Si la peticion esta mal formada de verdad, todos los eslabones fallaran y el
  error final los lista: N mensajes iguales se leen sin problema.
"""
from __future__ import annotations

import logging
from collections.abc import Iterator

from ..retrieval.base import Hit
from .base import Turno

log = logging.getLogger("labrag.llm.chain")

class ProviderChainExhausted(RuntimeError):
    """Fallaron todos los eslabones. Lleva el motivo de cada uno."""


# Errores de programacion: fallarian igual en el siguiente proveedor.
_NUESTROS = (TypeError, AttributeError, KeyError, NameError, IndexError)


def es_reintentable(exc: Exception) -> bool:
    """¿Merece la pena probar con el proveedor siguiente?

    Si, salvo que el fallo sea un error de programacion nuestro. Todo lo demas
    (cuota, clave, modelo, peticion rechazada, caida, red) deja inservible a ESE
    proveedor para esta consulta, y el siguiente puede no tener el problema.
    """
    return not isinstance(exc, _NUESTROS)


class ChainGenerator:
    """Prueba los generadores en orden hasta que uno empieza a responder."""

    provider = "chain"

    def __init__(self, generadores: list, nombres: list[str] | None = None):
        if not generadores:
            raise ValueError("la cadena necesita al menos un generador")
        self.generadores = generadores
        self.nombres = nombres or [g.provider for g in generadores]
        self._usado: int = 0
        self._intentos: list[dict] = []

    @property
    def model(self) -> str:
        """El modelo del proveedor que contesto (o el primero, antes de llamar)."""
        return self.generadores[self._usado].model

    @property
    def cadena(self) -> str:
        return ",".join(self.nombres)

    def stream(
        self, question: str, hits: list[Hit], history: list[Turno] | None = None
    ) -> Iterator[str]:
        self._intentos = []
        ultimo: Exception | None = None

        for indice, generador in enumerate(self.generadores):
            nombre = self.nombres[indice]
            try:
                flujo = generador.stream(question, hits, history)
                primero = next(flujo, None)
            except Exception as exc:
                if not es_reintentable(exc):
                    raise
                self._intentos.append({"provider": nombre, "error": str(exc)[:200]})
                if indice == len(self.generadores) - 1:
                    break  # se agoto la cadena: se resume abajo
                log.warning("%s no responde (%s); se prueba el siguiente", nombre, exc)
                ultimo = exc
                continue

            # Desde aqui ya hay texto en camino: si se cae a mitad, el error
            # sale tal cual. Coser dos respuestas seria peor que fallar.
            self._usado = indice
            if indice:
                log.info("contesta %s tras fallar %s", nombre, ", ".join(
                    i["provider"] for i in self._intentos))
            if primero is not None:
                yield primero
            yield from flujo
            return

        # Resumen de toda la cadena: con solo el ultimo error, "no obtuve
        # respuesta" no dice si fue cuota, caida o red, ni de quien.
        detalle = "; ".join(f"{i['provider']}: {i['error']}" for i in self._intentos)
        raise ProviderChainExhausted(
            f"ningun proveedor pudo responder ({detalle})"
        ) from ultimo

    def usage(self) -> dict:
        uso = dict(self.generadores[self._usado].usage())
        uso["provider"] = self.nombres[self._usado]
        if self._intentos:
            # Queda constancia de a quien se intento antes: explica por que la
            # respuesta viene de otro modelo del esperado.
            uso["fallback_from"] = [i["provider"] for i in self._intentos]
            uso["fallback_errors"] = [i["error"] for i in self._intentos]
        return uso
