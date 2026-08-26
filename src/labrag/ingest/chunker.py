"""Troceado de documentos.

Estrategia en dos pasos, deliberadamente en este orden:

1. Partir por **estructura**: titulo, capitulo, seccion, articulo, anexo,
   encabezados markdown y numeraciones tipo "3.2 Titulo". Un articulo de un
   convenio es la unidad semantica real, y cortarlo por la mitad es el error
   que mas dana al retrieval.
2. Solo *dentro* de cada seccion, cortar por tamano (~600 tokens) respetando
   parrafos y, si hace falta, frases. Nunca a mitad de palabra.

Se trabaja siempre con **rangos de caracteres** sobre el texto completo del
documento, de modo que el numero de pagina de cada fragmento sale de un mapa
de posiciones exacto y el solape no lo falsea.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from ..models import Page

# ---------------------------------------------------------------- parametros

# Medido sobre este corpus (convenio bilingue): con 5 fragmentos de 600 tokens
# el prompt se iba a 5.400 y no cabia en el limite del plan gratuito (8.000
# tokens/min), asi que no se podia subir k para mejorar el recall. Con 350 se
# pueden pasar 8-10 fragmentos por menos tokens que 3 antes.
TARGET_TOKENS = 350   # tamano al que se apunta
MAX_TOKENS = 500      # nunca se emite algo mas grande, salvo palabra unica
MIN_TOKENS = 40       # por debajo de esto se intenta fusionar con el vecino
OVERLAP_RATIO = 0.15  # solape con el fragmento anterior de la misma seccion


@dataclass(slots=True)
class Chunk:
    ord: int
    content: str
    heading_path: str | None
    page_from: int
    page_to: int
    token_count: int
    char_count: int = 0
    meta: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.char_count = len(self.content)


def count_tokens(text: str) -> int:
    """Estimacion de tokens sin dependencias.

    Medido contra los tokenizadores reales sobre este corpus: salen ~4,2
    caracteres por token. La estimacion anterior (palabras x 1,35) daba ~5,1 y
    por tanto se quedaba un 20% corta, de modo que los fragmentos "de 800
    tokens" eran de 1.100 de verdad. Con euskera de por medio la diferencia es
    mayor todavia, porque se parte en mas piezas.

    Se usa el maximo de las dos estimaciones para no volver a quedarse corto
    con texto muy troceable.
    """
    palabras = len(re.findall(r"\S+", text))
    return max(int(palabras * 1.35), len(text) // 4) + 1


# ------------------------------------------------------------- encabezados

_LEVELS = {
    "anexo": 1,
    "titulo": 1,
    "disposicion": 1,
    "capitulo": 2,
    "seccion": 3,
    "articulo": 4,
}

_RE_MD = re.compile(r"^(#{1,6})\s+(\S.*?)\s*$")
_RE_ESTRUCTURA = re.compile(
    r"^\s*(t[ií]tulo|cap[ií]tulo|secci[oó]n|anexo|disposici[oó]n)\b(.*)$",
    re.IGNORECASE,
)
_RE_ARTICULO = re.compile(
    r"^\s*(art[ií]culo|art\.)\s*(\d+\s*(?:bis|ter)?)\s*[.\-–:)]?\s*(.*)$",
    re.IGNORECASE,
)
_RE_NUMERICO = re.compile(r"^\s*(\d+(?:\.\d+)+)\.?\s+(\S.*)$")

_MAX_HEADING_CHARS = 90


def _fold(text: str) -> str:
    """minusculas sin acentos, para clasificar el tipo de encabezado."""
    return "".join(
        c
        for c in unicodedata.normalize("NFD", text.lower())
        if unicodedata.category(c) != "Mn"
    )


def _detect_heading(line: str) -> tuple[int, str] | None:
    """Devuelve (nivel, texto) si la linea es un encabezado."""
    stripped = line.strip()
    if not stripped:
        return None

    if m := _RE_MD.match(stripped):
        return len(m.group(1)), m.group(2).strip()

    if len(stripped) > _MAX_HEADING_CHARS:
        return None

    if m := _RE_ARTICULO.match(stripped):
        titulo = m.group(3).strip(" .-–:")
        num = re.sub(r"\s+", " ", m.group(2)).strip()
        return _LEVELS["articulo"], f"Articulo {num}" + (f". {titulo}" if titulo else "")

    if m := _RE_ESTRUCTURA.match(stripped):
        clave = _fold(m.group(1))
        clave = next((k for k in _LEVELS if clave.startswith(k)), "titulo")
        return _LEVELS[clave], stripped.rstrip(" .")

    # "3.2 Cambios de turno": se exige profundidad >= 2 para no confundirlo
    # con los apartados numerados ("1. El personal...") del propio articulado.
    if m := _RE_NUMERICO.match(stripped):
        if not stripped.endswith((",", ";", ":")):
            return 4 + m.group(1).count("."), stripped.rstrip(" .")

    # Linea entera en mayusculas: encabezado de facto en muchos convenios.
    letras = [c for c in stripped if c.isalpha()]
    if len(letras) >= 4 and all(c.isupper() for c in letras):
        if not stripped.endswith((".", ",", ";", ":")):
            return 3, stripped

    return None


# ------------------------------------------------------------------ paginas


def flatten(pages: list[Page]) -> tuple[str, list[tuple[int, int]]]:
    """Une las paginas y devuelve (texto, [(offset_inicio, page_no)])."""
    parts: list[str] = []
    mapa: list[tuple[int, int]] = []
    pos = 0
    for page in pages:
        mapa.append((pos, page.page_no))
        parts.append(page.content)
        pos += len(page.content) + 1  # el "\n" de union
    return "\n".join(parts), mapa


def _page_at(mapa: list[tuple[int, int]], offset: int) -> int:
    page_no = mapa[0][1]
    for start, no in mapa:
        if start > offset:
            break
        page_no = no
    return page_no


# ------------------------------------------------------------------ cortes


def _sections(text: str) -> list[tuple[str | None, int, int]]:
    """Divide el texto en (heading_path, inicio, fin) por estructura."""
    encontrados: list[tuple[int, int, int, str]] = []  # (ini, fin_linea, nivel, texto)
    pos = 0
    for line in text.split("\n"):
        if h := _detect_heading(line):
            encontrados.append((pos, pos + len(line), h[0], h[1]))
        pos += len(line) + 1

    if not encontrados:
        return [(None, 0, len(text))]

    secciones: list[tuple[str | None, int, int]] = []
    pila: list[tuple[int, str]] = []

    if encontrados[0][0] > 0:
        secciones.append((None, 0, encontrados[0][0]))

    for i, (ini, fin_linea, nivel, titulo) in enumerate(encontrados):
        while pila and pila[-1][0] >= nivel:
            pila.pop()
        pila.append((nivel, titulo))
        path = " > ".join(t for _, t in pila)
        siguiente = encontrados[i + 1] if i + 1 < len(encontrados) else None
        fin = siguiente[0] if siguiente else len(text)
        # El cuerpo empieza tras la linea del encabezado; el encabezado se
        # conserva aparte en heading_path, no duplicado en el contenido.
        cuerpo_ini = min(fin_linea + 1, fin)
        if text[cuerpo_ini:fin].strip():
            secciones.append((path, cuerpo_ini, fin))
        elif siguiente is None or siguiente[2] <= nivel:
            # Encabezado sin cuerpo y sin descendientes: si no se emitiera,
            # su texto se perderia del indice. Un "TITULO III" que si tiene
            # descendientes no hace falta: viaja en su heading_path.
            secciones.append((path, ini, fin_linea))
    return secciones


def _spans(text: str, start: int, end: int, pattern: str) -> list[tuple[int, int]]:
    """Trocea [start, end) por un separador, devolviendo rangos no vacios."""
    out: list[tuple[int, int]] = []
    pos = start
    for m in re.finditer(pattern, text[start:end]):
        corte = start + m.start()
        if text[pos:corte].strip():
            out.append((pos, corte))
        pos = start + m.end()
    if text[pos:end].strip():
        out.append((pos, end))
    return out or [(start, end)]


def _split_by_size(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """Agrupa parrafos (y si hace falta frases o palabras) hasta el objetivo."""
    unidades: list[tuple[int, int]] = []
    for ps, pe in _spans(text, start, end, r"\n\s*\n"):
        if count_tokens(text[ps:pe]) <= MAX_TOKENS:
            unidades.append((ps, pe))
            continue
        for ss, se in _spans(text, ps, pe, r"(?<=[.;:!?])\s+"):
            if count_tokens(text[ss:se]) <= MAX_TOKENS:
                unidades.append((ss, se))
                continue
            # Frase kilometrica (tablas, listados sin puntuar): corte duro por
            # palabras, que al menos nunca parte una palabra.
            palabras = list(re.finditer(r"\S+", text[ss:se]))
            trozo_ini = ss
            acumuladas = 0
            for w in palabras:
                acumuladas += 1
                if acumuladas * 1.35 >= TARGET_TOKENS:
                    unidades.append((trozo_ini, ss + w.end()))
                    trozo_ini = ss + w.end()
                    acumuladas = 0
            if text[trozo_ini:se].strip():
                unidades.append((trozo_ini, se))

    grupos: list[tuple[int, int]] = []
    cur_ini: int | None = None
    cur_fin = 0
    for us, ue in unidades:
        if cur_ini is None:
            cur_ini, cur_fin = us, ue
            continue
        if count_tokens(text[cur_ini:ue]) > MAX_TOKENS:
            grupos.append((cur_ini, cur_fin))
            cur_ini, cur_fin = us, ue
        else:
            cur_fin = ue
            if count_tokens(text[cur_ini:cur_fin]) >= TARGET_TOKENS:
                grupos.append((cur_ini, cur_fin))
                cur_ini = None
    if cur_ini is not None:
        grupos.append((cur_ini, cur_fin))

    # Colilla demasiado corta: se fusiona con el anterior si cabe.
    if len(grupos) >= 2 and count_tokens(text[grupos[-1][0]:grupos[-1][1]]) < MIN_TOKENS:
        prev = grupos[-2]
        fusion = (prev[0], grupos[-1][1])
        if count_tokens(text[fusion[0]:fusion[1]]) <= MAX_TOKENS + MIN_TOKENS:
            grupos[-2:] = [fusion]
    return grupos


def _with_overlap(text: str, start: int, seccion_ini: int) -> int:
    """Retrocede el inicio para solapar con el fragmento anterior."""
    margen = int(TARGET_TOKENS * OVERLAP_RATIO / 1.35)  # en palabras
    zona = text[seccion_ini:start]
    palabras = list(re.finditer(r"\S+", zona))
    if not palabras:
        return start
    tomadas = palabras[-margen:] if margen < len(palabras) else palabras
    return seccion_ini + tomadas[0].start()


# -------------------------------------------------------------------- api


def _absorb_orphans(chunks: list[Chunk]) -> list[Chunk]:
    """Fusiona secciones minusculas con su descendiente inmediato.

    Caso tipico: la linea de subtitulo de un capitulo ("Jornada y turnos"),
    que por si sola no responde a nada. Solo se fusiona cuando el fragmento
    siguiente cuelga jerarquicamente del mismo path, para que la cita del
    resultado siga siendo correcta.
    """
    out: list[Chunk] = []
    pendiente: Chunk | None = None
    for chunk in chunks:
        if pendiente is not None:
            desciende = pendiente.heading_path is None or (
                chunk.heading_path or ""
            ).startswith(pendiente.heading_path)
            if desciende:
                chunk.content = f"{pendiente.content}\n\n{chunk.content}"
                chunk.char_count = len(chunk.content)
                chunk.token_count = count_tokens(chunk.content)
                chunk.page_from = min(chunk.page_from, pendiente.page_from)
            else:
                out.append(pendiente)
            pendiente = None
        if chunk.token_count < MIN_TOKENS and chunk is not chunks[-1]:
            pendiente = chunk
            continue
        out.append(chunk)
    if pendiente is not None:
        out.append(pendiente)
    for i, chunk in enumerate(out):
        chunk.ord = i
    return out


def chunk_document(pages: list[Page]) -> list[Chunk]:
    """Trocea un documento ya cargado. Funcion pura: no toca la base de datos."""
    text, mapa = flatten(pages)
    if not text.strip():
        return []

    chunks: list[Chunk] = []
    for path, s, e in _sections(text):
        grupos = _split_by_size(text, s, e)
        for i, (gs, ge) in enumerate(grupos):
            ini = _with_overlap(text, gs, s) if i > 0 else gs
            contenido = text[ini:ge].strip()
            if not contenido:
                continue
            chunks.append(
                Chunk(
                    ord=len(chunks),
                    content=contenido,
                    heading_path=path,
                    page_from=_page_at(mapa, ini),
                    page_to=_page_at(mapa, max(ini, ge - 1)),
                    token_count=count_tokens(contenido),
                    meta={"overlaps_previous": i > 0},
                )
            )
    return _absorb_orphans(chunks)
