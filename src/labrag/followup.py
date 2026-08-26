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
import unicodedata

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

# Interrogativos y verbos de apoyo: aparecen en cualquier pregunta y no dicen
# de que se habla, asi que no cuentan como contenido propio.
_VACIAS = frozenset(
    """
    cuanto cuantos cuanta cuantas cuando donde como cual cuales quien quienes
    tengo tenemos tiene tienen puedo podemos corresponde corresponden hay
    seria pasa pasaria dice dicen debo debe deben
    """.split()
)

# Raices de las peticiones SOBRE LO YA DICHO: "resumemelo", "ampliame eso",
# "explicame mas", "traducelo". Tampoco dicen que buscar — dicen que hacer con
# la respuesta anterior. Caso real que lo motivo: "puedes resumirmelo?" se
# buscaba literalmente y el modelo resumia los fragmentos aleatorios que
# salieran (vacaciones y dietas, en lugar del protocolo del que se hablaba).
_META = (
    "resum", "ampli", "explic", "aclar", "detall", "concret", "traduc",
    "desarroll", "extend", "sintetiz", "puedes", "podrias", "dime", "dame",
    "cuentame", "sigue", "continu", "repite", "reformul",
)


def _sin_contenido(palabra: str) -> bool:
    """¿Esta palabra deja de decir de que se habla?"""
    return (
        len(palabra) <= 3
        or palabra in _VACIAS
        or palabra in _ANAFORAS
        or palabra.startswith(_META)
    )


def aporta_terminos(pregunta: str) -> bool:
    """¿La pregunta trae alguna palabra propia con la que buscar?

    "explicame el articulo 34" si (articulo); "puedes resumirmelo" no.
    """
    return any(
        not _sin_contenido(_sin_tildes(p))
        for p in _PALABRA.findall(pregunta.lower())
    )

_PALABRA = re.compile(r"[0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+")


def _sin_tildes(palabra: str) -> str:
    """Las listas de arriba estan sin acentos: "cuántos" tiene que coincidir."""
    return "".join(
        c for c in unicodedata.normalize("NFD", palabra)
        if unicodedata.category(c) != "Mn"
    )


def es_seguimiento(pregunta: str) -> bool:
    """Heuristica: ¿esta pregunta depende de la anterior?"""
    limpia = pregunta.strip().lower().lstrip("¿¡ ")
    if not limpia:
        return False
    if limpia.startswith(_CONECTORES):
        return True
    palabras = [_sin_tildes(p) for p in _PALABRA.findall(limpia)]
    if not palabras:
        return False
    if _ANAFORAS.intersection(palabras[:4]):
        return True
    # Sin ninguna palabra con contenido propio, la pregunta no se sostiene sola
    # ("¿cuántos?", "¿y eso?", "puedes resumirmelo"). Con al menos una, si
    # ("guarderia", "explicame el articulo 34").
    return not aporta_terminos(limpia)


def _normalizar(texto: str) -> str:
    """Para comparar preguntas: minusculas, sin tildes ni signos."""
    return " ".join(_sin_tildes(p) for p in _PALABRA.findall(texto.lower()))


def _significativas(texto: str) -> set[str]:
    """Palabras con contenido: las de mas de 3 letras, sin acentos."""
    return {_sin_tildes(p) for p in _PALABRA.findall(texto.lower()) if len(p) > 3}


def aporta_contexto(pregunta: str, anterior: str, umbral: float = 0.6) -> bool:
    """¿Anadir la pregunta anterior aporta algo?

    Si la nueva pregunta ya repite las palabras de la anterior, ampliar no
    informa: solo duplica terminos. Caso real que lo motivo: repetir "cuantas
    vacaciones tengo" (3 palabras, luego "seguimiento" por corta) se buscaba
    como "cuantas vacaciones tengo cuantas vacaciones tengo".
    """
    nuevas = _significativas(pregunta)
    if not nuevas:
        return True  # nada propio: depende por completo del contexto
    solapadas = len(nuevas & _significativas(anterior)) / len(nuevas)
    return solapadas < umbral


def _ancla(historial: list) -> str | None:
    """La ultima pregunta que se sostiene sola: la que lleva el tema.

    En una conversacion de seguimientos encadenados, las dos anteriores pueden
    ser "¿y si hay pernocta?" y "¿y si hay pernocta?" — ninguna dice de que se
    esta hablando. El tema esta en la ultima pregunta completa.
    """
    for turno in reversed(historial):
        if turno.pregunta.strip() and not es_seguimiento(turno.pregunta):
            return turno.pregunta
    return None


def solo_sobre_lo_anterior(pregunta: str) -> bool:
    """La pregunta no aporta ningun tema propio: habla de la respuesta anterior.

    Para estas ("resumemelo", "ampliame eso") no basta con buscar el tema en
    todo el corpus: hay que buscar DENTRO del documento del que se hablaba, o
    la mitad de los fragmentos serán de otros documentos y el modelo no podra
    resumir nada.
    """
    return bool(pregunta.strip()) and not aporta_terminos(pregunta)


def consulta_para_buscar(pregunta: str, historial: list) -> str:
    """Consulta con la que buscar: la pregunta, ampliada si es de seguimiento.

    Se anaden el TEMA (la ultima pregunta completa) y la pregunta inmediatamente
    anterior, sin repetirlas. No se anaden las respuestas: son prosa larga y
    diluyen los terminos que importan.

    Aprendido de un fallo real: coger "las dos ultimas" producia
    "y si hay pernocta? y si hay pernocta? y si es un primo?", que repite una
    pregunta y no menciona la hospitalizacion del padre por ningun lado.
    """
    if not historial or not es_seguimiento(pregunta):
        return pregunta
    if not aporta_contexto(pregunta, historial[-1].pregunta):
        return pregunta

    partes: list[str] = []
    vistas: set[str] = {_normalizar(pregunta)}
    for candidata in (_ancla(historial), historial[-1].pregunta):
        clave = _normalizar(candidata or "")
        if clave and clave not in vistas:
            vistas.add(clave)
            partes.append(candidata.strip())

    if not partes:
        return pregunta
    # La pregunta actual solo se anade si trae terminos propios: meter
    # "puedes resumirmelo" en la consulta solo introduce ruido lexico.
    cola = f" {pregunta}" if aporta_terminos(pregunta) else ""
    ampliada = f"{' '.join(partes)}{cola}"
    log.info("seguimiento: se busca %r en lugar de %r", ampliada, pregunta)
    return ampliada
