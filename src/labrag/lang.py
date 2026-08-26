"""Separacion de idiomas linea a linea, para el texto que se vectoriza.

El convenio es bilingue: el PDF trae castellano y euskera en columnas paralelas
y el extractor los entrega intercalados linea a linea. Eso arruina el embedding
del fragmento: la mitad de los tokens hablan otro idioma y el vector queda a
medio camino de los dos.

Medido sobre el corpus real, con la consulta "cuantas vacaciones tengo" y el
fragmento que la responde:

    texto tal cual (bilingue) ........ 0,454   <- perdia
    solo las lineas en castellano .... 0,606   <- gana

Es una heuristica, no un detector de idioma: se apoya en palabras funcionales y
sufijos muy frecuentes del euskera, que son suficientes para distinguir lineas
de un texto administrativo. No pretende clasificar prosa cualquiera.

El texto original NO se altera: esto solo decide QUE se vectoriza. Lo que se
muestra y se cita sigue siendo el fragmento completo, en los dos idiomas.
"""
from __future__ import annotations

import re

# Palabras funcionales y formas verbales muy frecuentes en euskera
# administrativo. No hay equivalentes en castellano que colisionen.
_EUSKERA = frozenset(
    """
    eta edo ez da dira den diren izan izango izateko ahal ahalko behar beharko
    ere hori horiek hau honen honi bere beren dute du ditu dituzte zaie zaio
    arabera baino baita bezala hala badagokio egin egiteko dela direla gabe
    barik artikulua atala urteko urtean langile langileak langileek langileen
    enpresa enpresak enpresaren lana lanaren lanean kasuan aldiz gutxienez
    gehienez orria kanpo barru aurretik ondoren guztiak bakoitzak hitzarmen
    hitzarmena oporrak oporraldia baimena baimenak soldata ordainduko
    """.split()
)

# Sufijos de declinacion vasca. Cortos a proposito: aparecen en casi cualquier
# frase en euskera.
_SUFIJOS = (
    "ak", "ek", "en", "eko", "ean", "etan", "rik", "tik", "raino", "tzen",
    "tzeko", "tzea", "gatik", "arekin", "entzat", "ari", "ari k",
)

# Proporcion de marcas de euskera a partir de la cual se descarta la linea.
# 0,25 es el valor con el que se hizo la medida citada arriba.
UMBRAL = 0.25

_PALABRA = re.compile(r"[0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+")

# Palabras castellanas igual de frecuentes: si una linea las lleva, es
# castellano aunque contenga algun sufijo que parezca vasco.
_CASTELLANO = frozenset(
    """
    de del la el los las un una unos unas y o que en por para con sin sobre
    entre desde hasta segun cuando donde como si no se le les su sus al lo
    dias meses anio anios trabajo trabajador trabajadores personal derecho
    articulo capitulo convenio empresa jornada horas turno vacaciones sera
    seran podra podran debera deberan tendra tendran
    """.split()
)


def es_euskera(linea: str) -> bool:
    """True si la linea parece euskera. Heuristica, no detector."""
    palabras = _PALABRA.findall(linea.lower())
    if not palabras:
        return False
    vascas = sum(1 for p in palabras if p in _EUSKERA)
    vascas += sum(1 for p in palabras if p.endswith(_SUFIJOS) and p not in _CASTELLANO)
    castellanas = sum(1 for p in palabras if p in _CASTELLANO)
    if castellanas > vascas:
        return False
    return vascas / len(palabras) > UMBRAL


def solo_castellano(texto: str, minimo: int = 40) -> str:
    """Devuelve el texto sin las lineas que parecen euskera.

    Si al filtrar queda menos de `minimo` caracteres se devuelve el texto
    original: un fragmento enteramente en euskera debe seguir siendo
    recuperable, aunque sea peor, en lugar de desaparecer del indice.
    """
    lineas = [l for l in texto.split("\n") if not es_euskera(l)]
    filtrado = "\n".join(l for l in lineas if l.strip()).strip()
    return filtrado if len(filtrado) >= minimo else texto
