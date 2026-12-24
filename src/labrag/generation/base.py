"""Contrato de generacion: prompt, historial y verificacion de citas.

La clase que habla con el proveedor (`OpenCodeGenerator`) implementa
`Generator`. El prompt, el troceado de la respuesta y la verificacion de citas
viven aqui, separados del transporte: cambiar de modelo dentro de OpenCode no
cambia lo que se le pide.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from typing import Protocol

from .. import config
from ..retrieval.base import Hit

# Anclaje: el modelo solo puede usar los fragmentos, tiene que citar, y tiene
# permiso explicito para decir que no lo sabe. Ese permiso es importante: sin
# el, un modelo tiende a rellenar el hueco inventando.
SYSTEM_PROMPT = """\
Eres un asistente de consulta documental interna. Respondes con precision y \
sin adornos, SIEMPRE en el mismo idioma en que está escrita la pregunta: si \
la pregunta está en euskera, respondes en euskera; si está en castellano, en \
castellano. Da igual el idioma de los fragmentos o el de la conversación \
anterior: manda el de la pregunta actual.

Reglas, sin excepciones:
1. Responde ÚNICAMENTE con la información contenida en los fragmentos que se \
te facilitan. No uses conocimiento general ni supongas nada que no esté escrito.
2. Cita cada afirmación con el número del fragmento del que sale, usando \
EXACTAMENTE este formato y ningún otro: [1], [2]. Si una frase se apoya en dos \
fragmentos, cita los dos seguidos: [1][3]. No uses ninguna otra notación de \
referencia.
3. Si los fragmentos no contienen la respuesta, dilo con claridad ("No lo \
encuentro en la documentación disponible"; en euskera, "Ez dut aurkitu \
eskuragarri dagoen dokumentazioan") y añade qué haría falta consultar. \
No completes el hueco con lo que te parezca probable.
4. Si los fragmentos se contradicen y son de la MISMA fecha (o no la tienen), \
dilo en lugar de elegir uno. Si son de fechas distintas, aplica la regla 10.
5. Cuando cites un plazo, una cantidad o una condición, reprodúcela exactamente \
como aparece en el texto.
6. Sé breve: dos o tres frases suelen bastar. No repitas la pregunta ni \
resumas los fragmentos que no usas.
7. Puede haber turnos anteriores de la conversación. Úsalos SOLO para entender \
a qué se refiere la pregunta (pronombres, "y si...", "eso"). Los datos siguen \
saliendo únicamente de los fragmentos de este turno: si el historial dice algo \
que los fragmentos actuales no respaldan, no lo repitas como hecho.
8. Si lo que te piden es RESUMIR, ampliar, explicar o traducir lo que ya se ha \
mostrado, hazlo con los fragmentos de este turno. Eso no es información que \
falte: es trabajo de síntesis sobre lo que tienes delante. No pidas "un resumen \
oficial", ni "el documento completo", ni más documentación: resume lo que hay, \
citando, y di qué partes no cubren los fragmentos si es el caso.
9. NO haces listados ni índices exhaustivos de un documento ("todos los \
artículos del convenio", "el índice", "lista todos los capítulos", "qué temas \
trata el documento entero"): solo ves unos pocos fragmentos y el resultado \
saldría incompleto. Si te lo piden, NO enumeres nada de lo que haya en los \
fragmentos; responde solo, en el idioma de la pregunta: "No puedo hacer \
listados completos de un documento: solo respondo a preguntas concretas. \
Pregúntame por un tema o un artículo determinado." (en euskera: "Ezin dut \
dokumentu baten zerrenda osorik egin: galdera zehatzei bakarrik erantzuten \
diet. Galdetu gai edo artikulu jakin bati buruz."). Esto no se aplica a una \
pregunta concreta cuya respuesta es una lista (por ejemplo, "qué licencias \
retribuidas hay"): esa se responde normalmente.
10. Cada fragmento lleva la fecha de su documento y te llegan ordenados del \
más reciente al más antiguo. Revísalos en ese orden y responde con lo MÁS \
RECIENTE: si un tema aparece en varias actas o versiones, lo que vale es lo \
del documento con fecha más reciente, e indica esa fecha (por ejemplo, "según \
el acta del 2025-10-14"). Lo anterior solo lo mencionas si cambia algo \
relevante ("antes era..."), siempre por detrás de lo reciente. Excepción: si \
la pregunta pide expresamente otra cosa (una fecha o un acta concreta, "la \
primera vez", "cómo era antes", la evolución o el histórico), responde a eso."""


@dataclass(slots=True)
class Citation:
    """Una marca [n] de la respuesta, resuelta a su fragmento."""

    marker: int
    chunk_id: int
    document_id: int
    citation: str
    page_from: int | None
    source_url: str | None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(slots=True)
class Answer:
    text: str
    citations: list[Citation] = field(default_factory=list)
    # Marcas [n] que el modelo escribio sin que exista ese fragmento. Son la
    # senal de alarma de esta fase: si aparecen, el modelo esta inventando.
    invalid_markers: list[int] = field(default_factory=list)
    model: str = ""
    provider: str = ""
    usage: dict = field(default_factory=dict)


@dataclass(slots=True)
class Turno:
    """Un turno anterior de la conversacion: lo que se pregunto y se respondio."""

    pregunta: str
    respuesta: str


class Generator(Protocol):
    provider: str
    model: str

    def stream(
        self, question: str, hits: list[Hit], history: list[Turno] | None = None
    ) -> Iterator[str]:
        """Devuelve el texto de la respuesta por trozos, en orden."""
        ...

    def usage(self) -> dict:
        """Consumo de la ultima llamada, si el proveedor lo informa."""
        ...


def build_context(hits: list[Hit]) -> str:
    """Fragmentos numerados desde 1, con su procedencia y la fecha del documento."""
    bloques = []
    for i, hit in enumerate(hits, start=1):
        fecha = hit.document_date or "sin fecha"
        bloques.append(f"[{i}] {hit.citation} (fecha del documento: {fecha})\n{hit.content}")
    return "\n\n".join(bloques)


def build_user_prompt(question: str, hits: list[Hit]) -> str:
    return (
        f"Fragmentos disponibles:\n\n{build_context(hits)}\n\n"
        f"---\n\nPregunta: {question}"
    )


def recortar_historial(
    history: list[Turno] | None,
    turnos: int | None = None,
    max_tokens: int | None = None,
) -> list[Turno]:
    """Deja los ultimos turnos que caben, descartando los mas antiguos.

    Dos topes, y los dos hacen falta: el numero de turnos y los tokens. El
    historial compite con los fragmentos por el limite de tokens por minuto del
    proveedor, asi que una conversacion larga podria dejar sin sitio a los
    fragmentos, que son lo que de verdad responde.
    """
    if not history:
        return []
    turnos = config.HISTORY_TURNS if turnos is None else turnos
    max_tokens = config.HISTORY_MAX_TOKENS if max_tokens is None else max_tokens

    recientes = history[-turnos:] if turnos > 0 else []
    if not recientes:
        return []

    salida: list[Turno] = []
    gastados = 0
    # De lo mas reciente a lo mas antiguo: si hay que tirar algo, se tira lo viejo.
    for turno in reversed(recientes):
        coste = (len(turno.pregunta) + len(turno.respuesta)) // 4 + 8
        if gastados + coste > max_tokens:
            break
        gastados += coste
        salida.append(turno)

    if not salida:
        # Ni un turno cabe entero. Quedarse sin historial seria lo peor: el
        # turno inmediatamente anterior es justo el que resuelve "eso", "y si".
        # Se conserva recortando la respuesta, que es la parte larga.
        ultimo = recientes[-1]
        hueco = max(max_tokens * 4 - len(ultimo.pregunta) - 32, 80)
        salida.append(Turno(ultimo.pregunta, ultimo.respuesta[:hueco] + " […]"))

    return list(reversed(salida))


# Cada modelo cita a su manera. Se aceptan las variantes vistas en la practica
# y se normalizan a [n]:
#   [1]  [1][2]  [1, 3]        -> el formato pedido
#   【1†L1-L4】                 -> lo que emiten los modelos gpt-oss
#   [Fragmento 2]              -> a veces, modelos pequenios
_VARIANTES = re.compile(
    r"【\s*(\d{1,2})\s*(?:†[^】]*)?】"          # 【1†L1-L4】
    r"|\[\s*(?:fragmento\s*)?(\d{1,2}(?:\s*,\s*\d{1,2})*)\s*\]",  # [1] / [1, 3]
    re.IGNORECASE,
)
_NUMERO = re.compile(r"\d{1,2}")


def normalize_markers(text: str) -> str:
    """Reescribe las variantes de cita al formato [n], sin tocar nada mas.

    No es maquillaje: sin esto la verificacion de citas no reconoce las marcas
    de algunos modelos y una respuesta correcta parece no tener fuentes.
    """

    def reemplazo(m: re.Match) -> str:
        grupo = m.group(1) or m.group(2) or ""
        return "".join(f"[{n}]" for n in _NUMERO.findall(grupo))

    return _VARIANTES.sub(reemplazo, text)


_MARKER = re.compile(r"\[(\d{1,2})\]")


def resolve_citations(text: str, hits: list[Hit]) -> tuple[list[Citation], list[int]]:
    """Resuelve las marcas [n] del texto contra los fragmentos entregados.

    Devuelve (citas validas en orden de aparicion, marcas invalidas). Las
    invalidas NO se borran del texto: se informan, para que quien lea la
    respuesta sepa que hay una referencia que no cuadra.
    """
    citas: list[Citation] = []
    invalidas: list[int] = []
    vistas: set[int] = set()

    for match in _MARKER.finditer(normalize_markers(text)):
        n = int(match.group(1))
        if n in vistas:
            continue
        vistas.add(n)
        if not 1 <= n <= len(hits):
            invalidas.append(n)
            continue
        hit = hits[n - 1]
        citas.append(
            Citation(
                marker=n,
                chunk_id=hit.chunk_id,
                document_id=hit.document_id,
                citation=hit.citation,
                page_from=hit.page_from if hit.paginated else None,
                source_url=hit.source_url,
            )
        )
    return citas, invalidas
