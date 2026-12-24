"""Busqueda semantica con pgvector.

Es la mitad que faltaba: la busqueda lexica encuentra fragmentos que comparten
palabras con la pregunta; esta encuentra fragmentos que comparten *significado*
aunque no compartan ni una palabra.
"""
from __future__ import annotations

import logging

import psycopg

from .. import config
from ..embeddings import Embedder
from .base import Hit

log = logging.getLogger("labrag.retrieval.vector")

_SELECT = """
    SELECT c.id            AS chunk_id,
           c.document_id,
           d.title,
           d.doc_type,
           c.heading_path,
           c.page_from,
           c.page_to,
           coalesce((d.meta->>'paginated')::bool, false) AS paginated,
           d.source_path,
           d.document_date,
           c.content,
           left(c.content, 300)
             || CASE WHEN length(c.content) > 300 THEN ' …' ELSE '' END AS snippet,
           -- <=> es distancia coseno: 0 = identico. Se invierte para que,
           -- como en el resto del sistema, mas alto sea mejor.
           1 - (c.embedding <=> %(vector)s::vector) AS score
      FROM chunks c
      JOIN documents d ON d.id = c.document_id
     WHERE c.embedding IS NOT NULL
       AND (%(doc_type)s::text IS NULL OR d.doc_type = %(doc_type)s::text)
       AND (%(documents)s::bigint[] IS NULL OR d.id = ANY(%(documents)s))
       AND (%(include_superseded)s::bool OR NOT (d.meta ? 'superseded'))
     ORDER BY c.embedding <=> %(vector)s::vector
     LIMIT %(k)s
"""


class VectorRetriever:
    name = "vector"

    def __init__(self, conn: psycopg.Connection, embedder: Embedder | None = None):
        self.conn = conn
        # Perezoso a proposito: construir el retriever no debe cargar un modelo
        # de cientos de MB. Se carga en la primera consulta que lo necesite.
        self._embedder = embedder

    @property
    def embedder(self) -> Embedder:
        if self._embedder is None:
            from ..embeddings import get_embedder

            self._embedder = get_embedder()
        return self._embedder

    def search(
        self,
        query: str,
        k: int = 5,
        doc_type: str | None = None,
        include_superseded: bool = False,
        documents: list[int] | None = None,
    ) -> list[Hit]:
        query = (query or "").strip()
        if not query:
            return []
        vector = self.embedder.embed_query(query)
        with self.conn.transaction():
            # ef_search es una variable de sesion: se fija dentro de la
            # transaccion para no contaminar la conexion, que vive en un pool.
            self.conn.execute(
                "SELECT set_config('hnsw.ef_search', %s, true)",
                (str(config.HNSW_EF_SEARCH),),
            )
            rows = list(
                self.conn.execute(
                    _SELECT,
                    {
                        "vector": vector,
                        "k": k,
                        "doc_type": doc_type,
                        "documents": documents,  # [] = ninguno (carpeta vacia), None = todos
                        "include_superseded": include_superseded,
                    },
                )
            )
        return [self._hit(r) for r in rows]

    @staticmethod
    def _hit(row: dict) -> Hit:
        from .lexical import LexicalRetriever

        # Se reutiliza el constructor de Hit de la pasada lexica: mismas
        # columnas, misma forma de cita, misma URL publica.
        return LexicalRetriever._hit(row, "vector")
