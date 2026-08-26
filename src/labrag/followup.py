"""Preguntas de seguimiento: las que solo tienen sentido con lo anterior.

"¿y si son mas de dos dias?" no contiene ni una palabra util para buscar. Sin
esto, el retrieval devuelve ruido y da igual que la LLM tenga memoria: nunca
vera el fragmento correcto.

La solucion aqui es deliberadamente barata: detectar que la pregunta es de
seguimiento y anadirle las palabras de la anterior SOLO para buscar. La
alternativa habitual —pedirle a la LLM que reescriba la pregunta— gasta una
llamada extra por turno, y con 8.000 tokens/min de cuota eso es caro.

Lo que se le manda a la LLM sigue siendo la pregunta original: la reescritura
solo afecta a la busqueda.
"""
from __future__ import annotations

import logging
import re

log = logging.getLogger("labrag.followup")

# Arranques que delatan continuacion.
_CONECTORES = (
    "y ", "y,", "pero ", "entonces", "ademas", "además", "tambien", "también",
    "en ese caso", "y si", "¿y", "o si", "aunque", "asi que", "así que",
)

# Referencias que apuntan a algo dicho antes.
_ANAFORAS = frozenset(
    """
    eso esa ese esos esas esto este estos estas ello ellos ellas ahi ahí alli
    allí mismo misma lo la le les su sus dicho dicha aquello aquel aquella
    """.split()
)

# Por debajo de estas palabras, una pregunta casi nunca se sostiene sola.
CORTA = 5

_PALABRA = re.compile(r"[0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+")


def es_seguimiento(pregunta: str) -> bool:
    """Heuristica: ¿esta pregunta depende de la anterior?"""
    limpia = pregunta.strip().lower().lstrip("¿¡ ")
    if not limpia:
        return False
    if limpia.startswith(_CONECTORES):
        return True
    palabras = _PALABRA.findall(limpia)
    if not palabras:
        return False
    if len(palabras) <= CORTA:
        return True
    return bool(_ANAFORAS.intersection(palabras[:4]))


def consulta_para_buscar(
    pregunta: str, historial: list, contexto: int = 2
) -> str:
    """Consulta con la que buscar: la pregunta, ampliada si es de seguimiento.

    Se añaden las ÚLTIMAS preguntas anteriores, no las respuestas: las
    respuestas son prosa larga y meterlas diluye los terminos que importan.
    """
    if not historial or not es_seguimiento(pregunta):
        return pregunta
    anteriores = [t.pregunta for t in historial[-contexto:] if t.pregunta.strip()]
    if not anteriores:
        return pregunta
    ampliada = f"{' '.join(anteriores)} {pregunta}"
    log.info("seguimiento: se busca %r en lugar de %r", ampliada, pregunta)
    return ampliada
