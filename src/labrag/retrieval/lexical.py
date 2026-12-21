"""Recuperacion lexica sobre Postgres. Sin modelos: solo texto.

Dos pasadas que se FUSIONAN, mas una red de seguridad:

1. `websearch_to_tsquery`: une los terminos con AND. Precisa pero excluyente.
2. Los mismos terminos unidos con OR, ordenados por `ts_rank_cd`.

Las dos se combinan con RRF (Reciprocal Rank Fusion). No basta con usar OR de
respaldo cuando AND no devuelve nada, y esto se aprendio de un fallo real: una
pregunta del tipo "cuantas vacaciones tengo" devolvia varios fragmentos por la
pasada AND, todos hablando *alrededor* del tema, mientras el articulo que de
verdad responde no contenia la palabra "cuantas" y quedaba fuera. La pasada OR
si lo encontraba, pero nunca llegaba a ejecutarse.

RRF suma 1/(60+puesto) de cada lista: no requiere que las puntuaciones sean
comparables, que es justo el problema entre ts_rank de dos consultas distintas.

3. Si ninguna de las dos devuelve nada, similitud por trigramas con
   `word_similarity`, que
   compara la consulta con la mejor palabra del fragmento. Cubre erratas
   ("turnso", "cuadranes") donde el stemming no llega. Ojo: `similarity()` a
   secas NO sirve aqui, porque compara con el fragmento entero y en textos
   largos el resultado siempre queda por debajo de cualquier umbral util.

Lo que esta busqueda NO hace es entender sinonimos: "modificacion de jornada"
no encontrara "cambio de turno". Ese es exactamente el trabajo de la FASE 6, y
la razon de medir el recall de esta fase antes (FASE 5).
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from urllib.parse import quote
from urllib.request import pathname2url

import psycopg

from .. import config
from .base import Hit

log = logging.getLogger(__name__)

# Marcadores del resaltado. Texto plano a proposito: el frontend puede
# resaltarlos sin interpretar HTML.
_START_SEL = "**"
_STOP_SEL = "**"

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
           c.content,
"""

# Los casts explicitos son obligatorios: sin ellos Postgres no puede deducir
# el tipo de un parametro que solo aparece en un IS NULL (AmbiguousParameter).
_WHERE_COMUN = """
      AND (%(doc_type)s::text IS NULL OR d.doc_type = %(doc_type)s::text)
      AND (%(documents)s::bigint[] IS NULL OR d.id = ANY(%(documents)s))
      AND (%(include_superseded)s::bool OR NOT (d.meta ? 'superseded'))
"""


class LexicalRetriever:
    name = "lexical"

    # Umbral de word_similarity. Medido sobre el corpus: las erratas quedan
    # entre 0,55 y 0,90; un sinonimo se queda en 0,26 y el ruido por debajo de
    # 0,20. 0,5 es el corte que deja pasar erratas y no sinonimos.
    trigram_threshold = 0.50

    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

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
        params = {
            "q": query,
            "k": k,
            "doc_type": doc_type,
            "documents": documents or None,
            "include_superseded": include_superseded,
            "start_sel": _START_SEL,
            "stop_sel": _STOP_SEL,
        }
        # Se piden mas resultados de los necesarios en cada pasada: la fusion
        # reordena, y un fragmento en el puesto 8 de una lista puede acabar
        # entre los primeros al aparecer tambien en la otra.
        amplio = params | {"k": max(k * 3, 10)}
        estrictos = self._tsquery(amplio)
        amplios = self._tsquery_or(amplio)
        fusionados = self._rrf(estrictos, amplios, k)
        if fusionados:
            return fusionados
        return self._trigram(params)

    # Constante habitual de RRF: amortigua la diferencia entre los primeros
    # puestos, que en listas cortas seria desproporcionada.
    rrf_k = 60

    def _rrf(self, *listas_y_k) -> list[Hit]:
        """Fusiona listas por puesto (Reciprocal Rank Fusion)."""
        *listas, k = listas_y_k
        puntos: dict[int, float] = {}
        mejores: dict[int, Hit] = {}
        for lista in listas:
            for puesto, hit in enumerate(lista, start=1):
                puntos[hit.chunk_id] = puntos.get(hit.chunk_id, 0.0) + 1 / (
                    self.rrf_k + puesto
                )
                # Se conserva la version de la pasada mas precisa (la primera
                # que lo vio), que trae el snippet mejor resaltado.
                mejores.setdefault(hit.chunk_id, hit)
        ordenados = sorted(
            mejores.values(), key=lambda h: (-puntos[h.chunk_id], h.chunk_id)
        )
        for hit in ordenados:
            hit.score = round(puntos[hit.chunk_id], 6)
        return ordenados[:k]

    def _tsquery(self, params: dict) -> list[Hit]:
        sql = (
            _SELECT
            + """
               ts_headline('spanish', c.content,
                           websearch_to_tsquery('spanish', %(q)s),
                           'MaxWords=45, MinWords=20, ShortWord=3,'
                           'StartSel=' || %(start_sel)s || ','
                           'StopSel='  || %(stop_sel)s  || ', MaxFragments=2,'
                           'FragmentDelimiter= … ') AS snippet,
               ts_rank_cd(c.tsv, websearch_to_tsquery('spanish', %(q)s)) AS score
          FROM chunks c
          JOIN documents d ON d.id = c.document_id
         WHERE c.tsv @@ websearch_to_tsquery('spanish', %(q)s)
        """
            + _WHERE_COMUN
            + " ORDER BY score DESC, c.id LIMIT %(k)s"
        )
        return [self._hit(r, "tsquery") for r in self.conn.execute(sql, params)]

    # Palabras de 3 o mas caracteres; el diccionario espanol ya descarta las
    # vacias ("con", "de") al construir la tsquery.
    _PALABRA = re.compile(r"[0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñ]{3,}")

    def _tsquery_or(self, params: dict) -> list[Hit]:
        """Los mismos terminos, unidos con OR y ordenados por relevancia.

        Recupera la pregunta en lenguaje natural: basta con que el fragmento
        comparta algunas palabras, y `ts_rank_cd` pone arriba el que comparte
        mas y mas cerca.
        """
        terminos = self._PALABRA.findall(params["q"])
        if len(terminos) < 2:
            return []  # con un solo termino, la pasada AND ya lo intento
        consulta = " | ".join(terminos)
        params = params | {"q_or": consulta}
        sql = (
            _SELECT
            + """
               ts_headline('spanish', c.content,
                           to_tsquery('spanish', %(q_or)s),
                           'MaxWords=45, MinWords=20, ShortWord=3,'
                           'StartSel=' || %(start_sel)s || ','
                           'StopSel='  || %(stop_sel)s  || ', MaxFragments=2,'
                           'FragmentDelimiter= … ') AS snippet,
               ts_rank_cd(c.tsv, to_tsquery('spanish', %(q_or)s)) AS score
          FROM chunks c
          JOIN documents d ON d.id = c.document_id
         WHERE c.tsv @@ to_tsquery('spanish', %(q_or)s)
        """
            + _WHERE_COMUN
            + " ORDER BY score DESC, c.id LIMIT %(k)s"
        )
        try:
            rows = list(self.conn.execute(sql, params))
        except psycopg.errors.SyntaxError:
            # Un termino raro puede romper to_tsquery; no vale tumbar la
            # consulta por eso.
            log.warning("to_tsquery no acepto %r", consulta)
            self.conn.rollback()
            return []
        if rows:
            log.info("'%s': sin coincidencia AND, se usa OR", params["q"])
        return [self._hit(r, "tsquery_or") for r in rows]

    def _trigram(self, params: dict) -> list[Hit]:
        params = params | {"threshold": self.trigram_threshold}
        sql = (
            _SELECT
            + """
               left(c.content, 300)
                 || CASE WHEN length(c.content) > 300 THEN ' …' ELSE '' END
                 AS snippet,
               word_similarity(%(q)s, c.content) AS score
          FROM chunks c
          JOIN documents d ON d.id = c.document_id
         WHERE %(q)s <%% c.content
        """
            + _WHERE_COMUN
            + " ORDER BY score DESC, c.id LIMIT %(k)s"
        )
        # El operador <% (consulta a la izquierda, texto a la derecha; %> es
        # el conmutado) usa el indice GIN, pero su umbral es una variable de
        # sesion: se fija dentro de la transaccion (is_local=true) para no
        # contaminar la conexion, que vive en un pool.
        with self.conn.transaction():
            self.conn.execute(
                "SELECT set_config('pg_trgm.word_similarity_threshold', %s, true)",
                (str(self.trigram_threshold),),
            )
            rows = list(self.conn.execute(sql, params))
        if rows:
            log.info("'%s': sin coincidencia lexica, se usa trigramas", params["q"])
        return [self._hit(r, "trigram") for r in rows]

    @staticmethod
    def _file_url(source_path: str) -> str:
        """file:// con la ruta escapada. Los espacios son lo habitual aqui."""
        return "file://" + pathname2url(config.ruta_visible(source_path))

    @staticmethod
    def _source_url(source_path: str) -> str | None:
        """URL publica del original, si DOCS_BASE_URL esta configurado."""
        if not config.DOCS_BASE_URL:
            return None
        if not Path(source_path).is_absolute():
            return f"{config.DOCS_BASE_URL}/{quote(source_path)}"
        try:
            relativa = Path(source_path).resolve().relative_to(config.DOCS_PATH)
        except ValueError:
            # El fichero esta fuera de DOCS_PATH: no hay URL publica que valga.
            return None
        return f"{config.DOCS_BASE_URL}/{quote(str(relativa))}"

    @classmethod
    def _hit(cls, row: dict, matched_by: str) -> Hit:
        return Hit(
            chunk_id=row["chunk_id"],
            document_id=row["document_id"],
            title=row["title"],
            doc_type=row["doc_type"],
            heading_path=row["heading_path"],
            page_from=row["page_from"],
            page_to=row["page_to"],
            paginated=row["paginated"],
            content=row["content"],
            snippet=row["snippet"],
            score=float(row["score"]),
            matched_by=matched_by,
            source_url=cls._source_url(row["source_path"]),
            local_path=config.ruta_visible(row["source_path"]),
            file_url=cls._file_url(row["source_path"]),
        )
