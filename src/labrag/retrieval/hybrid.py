"""Busqueda hibrida: lexica + vectorial, fusionadas por puesto (RRF).

Por que RRF y no sumar puntuaciones: `ts_rank_cd` y la similitud coseno no
comparten escala ni distribucion. Sumarlas da resultados peores que cualquiera
de las dos por separado, porque una domina a la otra por razones aritmeticas y
no por relevancia. RRF solo mira el PUESTO en cada lista, que si es comparable.

    score = Σ  peso_lista / (60 + puesto_en_esa_lista)
"""
from __future__ import annotations

import logging

import psycopg

from .. import config
from ..embeddings import Embedder
from .base import Hit, reservar_documentos_ausentes
from .lexical import LexicalRetriever
from .vector import VectorRetriever

log = logging.getLogger("labrag.retrieval.hybrid")

RRF_K = 60


class HybridRetriever:
    name = "hybrid"

    def __init__(self, conn: psycopg.Connection, embedder: Embedder | None = None):
        self.conn = conn
        self.lexical = LexicalRetriever(conn)
        # VectorRetriever no carga nada hasta que se le consulta.
        self.vector = VectorRetriever(conn, embedder)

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

        # Se pide de mas a cada pasada: un fragmento que sale octavo en las dos
        # listas puede merecer estar entre los primeros del resultado.
        amplio = max(k * 3, 10)
        kwargs = {
            "doc_type": doc_type,
            "include_superseded": include_superseded,
            "documents": documents,
        }

        # Peso 0 = pasada desactivada, y no se ejecuta. Asi
        # HYBRID_WEIGHT_VECTOR=0 tambien evita pagar el coste de vectorizar la
        # consulta, que es justo lo que se quiere al comparar recuperadores.
        lexicos = (
            self.lexical.search(query, k=amplio, **kwargs)
            if config.HYBRID_WEIGHT_LEXICAL
            else []
        )
        vectoriales = []
        if config.HYBRID_WEIGHT_VECTOR:
            try:
                vectoriales = self.vector.search(query, k=amplio, **kwargs)
            except Exception:
                # Sin vectores (columna vacia, modelo no disponible) la busqueda
                # sigue funcionando en modo lexico en lugar de caerse.
                log.exception("la pasada vectorial fallo; se usa solo la lexica")

        # Terminos poco frecuentes de la pregunta, como lista aparte: un
        # documento que comparte la unica palabra rara ("sabatico") no puede
        # perder contra un convenio enorme que comparte las corrientes y
        # ademas sale en la pasada vectorial. Caso real: un acta en euskera
        # sobre el año sabatico no aparecia nunca. Ver LexicalRetriever._raros.
        raros = self.lexical.ultimos_raros if lexicos else []
        top = self._fusionar(
            [(lexicos, config.HYBRID_WEIGHT_LEXICAL),
             (vectoriales, config.HYBRID_WEIGHT_VECTOR),
             (raros, config.HYBRID_WEIGHT_RARE)],
            k,
        )
        return reservar_documentos_ausentes(top, raros, k)

    @staticmethod
    def _fusionar(listas: list[tuple[list[Hit], float]], k: int) -> list[Hit]:
        puntos: dict[int, float] = {}
        hits: dict[int, Hit] = {}
        procedencia: dict[int, list[str]] = {}

        for lista, peso in listas:
            for puesto, hit in enumerate(lista, start=1):
                puntos[hit.chunk_id] = puntos.get(hit.chunk_id, 0.0) + peso / (
                    RRF_K + puesto
                )
                hits.setdefault(hit.chunk_id, hit)
                procedencia.setdefault(hit.chunk_id, []).append(hit.matched_by)

        for chunk_id, hit in hits.items():
            hit.score = round(puntos[chunk_id], 6)
            # Se conserva de donde viene: un fragmento que aparece en las dos
            # listas es la senial mas fuerte que da este sistema.
            hit.matched_by = "+".join(dict.fromkeys(procedencia[chunk_id]))

        ordenados = sorted(
            hits.values(), key=lambda h: (-puntos[h.chunk_id], h.chunk_id)
        )
        top = ordenados[:k]
        if not config.HYBRID_RESERVE:
            return top

        # Red de seguridad: los primeros puestos de cada pasada tienen que
        # llegar al resultado. Se anaden al FINAL del top-k, no al principio:
        # medido sobre el set de evaluacion, colocarlos delante sube el
        # recall pero hunde el MRR, porque desplaza hacia abajo a los que la
        # fusion habia puesto arriba con razon.
        en_top = {h.chunk_id for h in top}
        faltan = [
            hits[lista[i].chunk_id]
            for i in range(config.HYBRID_RESERVE)
            for lista, peso in listas
            if peso and len(lista) > i and lista[i].chunk_id not in en_top
        ]
        if not faltan:
            return top
        faltan = list({h.chunk_id: h for h in faltan}.values())
        return top[: max(0, k - len(faltan))] + faltan
