"""Modelos de embeddings: texto -> vector.

Interfaz unica con dos implementaciones, igual que en la generacion: cambiar de
modelo es cambiar `EMBED_PROVIDER`/`EMBED_MODEL`, no tocar el codigo.

Aqui, al contrario que con la LLM, lo LOCAL es la opcion sensata: un modelo de
embeddings pequenio ocupa ~120M de parametros, cabe de sobra en un N100, no
tiene limite de peticiones y evita mandar cada consulta a un tercero. Una API
gratuita seria peor: 2.500 fragmentos agotarian la cuota, y cada busqueda
pagaria latencia de red.
"""
from __future__ import annotations

import logging
from typing import Protocol

from . import config

log = logging.getLogger("labrag.embeddings")


class Embedder(Protocol):
    provider: str
    model: str
    dim: int

    def embed_passages(self, textos: list[str]) -> list[list[float]]:
        """Vectores para indexar fragmentos."""
        ...

    def embed_query(self, texto: str) -> list[float]:
        """Vector para una consulta. NO es lo mismo que un fragmento."""
        ...


class FastEmbedEmbedder:
    """Modelo local sobre ONNX Runtime (fastembed).

    Es el proveedor por defecto y la razon es el peso: sentence-transformers
    arrastra PyTorch con dependencias de CUDA — varios GB para una maquina sin
    GPU, y peor todavia en el NAS. ONNX Runtime hace el mismo trabajo en unos
    300 MB y va mas rapido en CPU.
    """

    provider = "fastembed"

    def __init__(self, model: str | None = None):
        from fastembed import TextEmbedding

        self.model = model or config.EMBED_MODEL
        log.info("cargando modelo de embeddings %s", self.model)
        self._te = TextEmbedding(model_name=self.model)
        soportados = {
            m["model"]: m["dim"] for m in TextEmbedding.list_supported_models()
        }
        self.dim = int(soportados[self.model])
        if self.dim != config.EMBED_DIM:
            raise ValueError(
                f"{self.model} produce vectores de {self.dim} dimensiones pero "
                f"EMBED_DIM={config.EMBED_DIM}. La columna de la base de datos "
                f"tiene tamanio fijo: ajusta EMBED_DIM, recrea la columna y "
                f"vuelve a ejecutar `make embed-all`."
            )
        # Los modelos e5/bge estan entrenados con prefijos distintos para
        # consulta y documento; fastembed los aplica en query_embed/passage_embed.
        nombre = self.model.lower()
        self._asimetrico = "e5" in nombre or "bge" in nombre

    @staticmethod
    def _normalizar(v) -> list[float]:
        norma = float((sum(float(x) * float(x) for x in v)) ** 0.5) or 1.0
        return [float(x) / norma for x in v]

    def embed_passages(self, textos: list[str]) -> list[list[float]]:
        generador = (
            self._te.passage_embed(textos) if self._asimetrico else self._te.embed(textos)
        )
        return [self._normalizar(v) for v in generador]

    def embed_query(self, texto: str) -> list[float]:
        generador = (
            self._te.query_embed([texto]) if self._asimetrico else self._te.embed([texto])
        )
        return self._normalizar(next(iter(generador)))


class SentenceTransformerEmbedder:
    """Modelo local via sentence-transformers.

    Los modelos de la familia e5 exigen prefijos distintos para consulta y
    documento ("query: " / "passage: "). Olvidarlos degrada el recall de forma
    notable y silenciosa, asi que se aplican aqui y no en quien llama.
    """

    provider = "sentence-transformers"

    def __init__(self, model: str | None = None):
        from sentence_transformers import SentenceTransformer

        self.model = model or config.EMBED_MODEL
        log.info("cargando modelo de embeddings %s", self.model)
        self._st = SentenceTransformer(self.model, device="cpu")
        self.dim = int(self._st.get_sentence_embedding_dimension())
        if self.dim != config.EMBED_DIM:
            raise ValueError(
                f"{self.model} produce vectores de {self.dim} dimensiones pero "
                f"EMBED_DIM={config.EMBED_DIM}. La columna de la base de datos "
                f"tiene un tamanio fijo: ajusta EMBED_DIM y recrea la columna."
            )
        # e5, multilingual-e5 y bge usan prefijos; otros modelos no.
        nombre = self.model.lower()
        self._prefijos = "e5" in nombre or "bge" in nombre

    def _codificar(self, textos: list[str], prefijo: str) -> list[list[float]]:
        if self._prefijos:
            textos = [f"{prefijo}{t}" for t in textos]
        vectores = self._st.encode(
            textos,
            batch_size=config.EMBED_BATCH,
            # Norma 1: con vectores normalizados la distancia coseno de pgvector
            # es directamente comparable y el indice HNSW rinde mejor.
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        return [v.tolist() for v in vectores]

    def embed_passages(self, textos: list[str]) -> list[list[float]]:
        return self._codificar(textos, "passage: ")

    def embed_query(self, texto: str) -> list[float]:
        return self._codificar([texto], "query: ")[0]


class OllamaEmbedder:
    """Modelo de embeddings servido por Ollama (para el NAS, si se prefiere)."""

    provider = "ollama"

    def __init__(self, model: str | None = None, base_url: str | None = None):
        self.model = model or config.EMBED_MODEL
        self.base_url = (base_url or config.OLLAMA_URL).rstrip("/")
        self.dim = config.EMBED_DIM
        self._prefijos = "e5" in self.model.lower() or "bge" in self.model.lower()

    def _pedir(self, textos: list[str], prefijo: str) -> list[list[float]]:
        import httpx

        if self._prefijos:
            textos = [f"{prefijo}{t}" for t in textos]
        # trust_env=False: Ollama es local y el proxy del entorno lo romperia.
        with httpx.Client(timeout=httpx.Timeout(300.0), trust_env=False) as cliente:
            res = cliente.post(
                f"{self.base_url}/api/embed",
                json={"model": self.model, "input": textos},
            )
            res.raise_for_status()
            vectores = res.json()["embeddings"]
        return [self._normalizar(v) for v in vectores]

    @staticmethod
    def _normalizar(v: list[float]) -> list[float]:
        norma = sum(x * x for x in v) ** 0.5 or 1.0
        return [x / norma for x in v]

    def embed_passages(self, textos: list[str]) -> list[list[float]]:
        return self._pedir(textos, "passage: ")

    def embed_query(self, texto: str) -> list[float]:
        return self._pedir([texto], "query: ")[0]


class EmbedderUnavailable(Exception):
    pass


_cache: dict[tuple[str, str], Embedder] = {}


def get_embedder(cached: bool = True) -> Embedder:
    """Devuelve el embedder configurado, cargando el modelo una sola vez.

    Cargar un modelo de embeddings cuesta cientos de MB de RAM y unos segundos:
    hacerlo por peticion seria inviable, asi que se guarda por (proveedor,
    modelo).
    """
    clave = (config.EMBED_PROVIDER, config.EMBED_MODEL)
    if cached and clave in _cache:
        return _cache[clave]
    embedder = _construir()
    if cached:
        _cache[clave] = embedder
    return embedder


def _construir() -> Embedder:
    proveedor = config.EMBED_PROVIDER
    if proveedor in ("fastembed", "onnx", "local"):
        try:
            return FastEmbedEmbedder()
        except ImportError as exc:
            raise EmbedderUnavailable(
                "falta fastembed: pip install -r requirements.txt"
            ) from exc
    if proveedor in ("sentence-transformers", "st"):
        try:
            return SentenceTransformerEmbedder()
        except ImportError as exc:
            raise EmbedderUnavailable(
                "falta sentence-transformers: pip install -r requirements.txt"
            ) from exc
    if proveedor == "ollama":
        return OllamaEmbedder()
    raise EmbedderUnavailable(f"EMBED_PROVIDER desconocido: {proveedor!r}")
