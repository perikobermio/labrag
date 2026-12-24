"""Interfaz comun de recuperacion.

Todo lo que busque fragmentos implementa `Retriever` y devuelve `Hit`. Las
fases 6 (vectorial, hibrido) anaden implementaciones nuevas sin que la API ni
el frontend cambien: solo cambia que objeto se instancia.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Protocol


@dataclass(slots=True)
class Hit:
    chunk_id: int
    document_id: int
    title: str
    doc_type: str | None
    heading_path: str | None
    page_from: int | None
    page_to: int | None
    paginated: bool
    content: str
    snippet: str
    score: float
    matched_by: str  # "tsquery" | "trigram" | "vector" ...
    # Solo si DOCS_BASE_URL esta configurado: URL publica del original.
    source_url: str | None = None
    # Ruta natural en disco y su file:// equivalente. La interfaz las muestra
    # como enlace: son la ruta de verdad del documento.
    local_path: str | None = None
    file_url: str | None = None
    # Fecha interna del documento (la del acta), ISO 'AAAA-MM-DD' o None.
    # Sirve para dar a la IA lo mas reciente primero.
    document_date: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def citation(self) -> str:
        """Cita legible: lo que se muestra encima del fragmento."""
        partes = [self.title]
        if self.heading_path:
            partes.append(self.heading_path)
        if self.paginated and self.page_from:
            partes.append(
                # Euskarazko laburdura: "12. or." / "12-14. or."
                f"{self.page_from}. or."
                if self.page_from == self.page_to
                else f"{self.page_from}-{self.page_to}. or."
            )
        return " · ".join(partes)


class Retriever(Protocol):
    name: str

    def search(
        self,
        query: str,
        k: int = 5,
        doc_type: str | None = None,
        include_superseded: bool = False,
        # Limita la busqueda a documentos concretos. Lo usa una peticion del
        # tipo "resumemelo": hay que buscar DENTRO del documento del que se
        # estaba hablando, no en todo el corpus.
        documents: list[int] | None = None,
    ) -> list[Hit]: ...


def reservar_documentos_ausentes(
    top: list[Hit], raros: list[Hit], k: int, maximo: int = 3
) -> list[Hit]:
    """Garantiza sitio a un documento que solo encuentran los terminos raros.

    Caso real: un acta en euskera sobre el año sabatico (5 fragmentos) frente
    a un convenio de 2.500. El convenio comparte las palabras corrientes de la
    pregunta y ademas sale en la pasada vectorial, asi que llenaba los 8
    puestos; el acta, la unica que hablaba del tema, no aparecia nunca.

    Si los primeros resultados por terminos raros son de documentos que no
    estan en el top, ocupan los ultimos puestos (hasta `maximo`). Si son de
    documentos que ya estan, no se toca nada: por eso no afecta a las
    preguntas que el corpus ya resolvia bien.
    """
    presentes = {h.document_id for h in top}
    elegidos: list[Hit] = []
    for hit in raros[:k]:
        if len(elegidos) >= maximo:
            break
        if hit.document_id not in presentes and all(hit.chunk_id != h.chunk_id for h in top):
            elegidos.append(hit)
    if not elegidos:
        return top
    return top[: max(0, k - len(elegidos))] + elegidos


def mas_recientes_primero(hits: list[Hit]) -> list[Hit]:
    """Los mismos fragmentos, del documento mas reciente al mas antiguo.

    Ordena por la fecha interna del documento (la del acta, no la de subida).
    sorted es estable: entre fragmentos de la misma fecha se respeta el orden
    de relevancia. Los que no tienen fecha van al final.
    """
    con_fecha = sorted(
        (h for h in hits if h.document_date),
        key=lambda h: h.document_date,
        reverse=True,
    )
    return con_fecha + [h for h in hits if not h.document_date]
