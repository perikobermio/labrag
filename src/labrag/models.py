"""Tipos compartidos. `Hit` llegara en la FASE 3."""
from __future__ import annotations

from dataclasses import dataclass, field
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

    @property
    def page_count(self) -> int:
        return len(self.pages)

    @property
    def char_count(self) -> int:
        return sum(len(p.content) for p in self.pages)
