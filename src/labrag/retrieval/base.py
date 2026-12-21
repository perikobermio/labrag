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
