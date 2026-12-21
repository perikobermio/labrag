"""Tipos compartidos. `Hit` llegara en la FASE 3."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any


@dataclass(slots=True)
class Page:
    """Una pagina de texto extraido. `page_no` empieza en 1."""

    page_no: int
    content: str


@dataclass(slots=True)
class LoadedDocument:
    """Resultado de un loader, antes de tocar la base de datos."""

    source_path: str
    title: str
    sha256: str
    doc_type: str | None = None
    pages: list[Page] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    # Fecha del propio documento, no la de incorporacion (esa la pone la base).
    document_date: date | None = None

    @property
    def page_count(self) -> int:
        return len(self.pages)

    @property
    def char_count(self) -> int:
        return sum(len(p.content) for p in self.pages)
