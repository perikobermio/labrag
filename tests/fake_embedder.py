"""Embedder determinista para tests: sin modelo, sin descargas, reproducible.

Proyecta palabras a dimensiones por hash (bolsa de palabras con signo) y
normaliza. No entiende sinonimos — no es su trabajo: sirve para probar la
fontaneria de pgvector, el orden por distancia y la fusion RRF.
"""
from __future__ import annotations

import hashlib
import math
import re


class FakeEmbedder:
    provider = "fake"
    model = "fake-384"
    dim = 384

    def __init__(self, dim: int = 384):
        self.dim = dim
        self.llamadas: list[tuple[str, int]] = []

    def _vector(self, texto: str) -> list[float]:
        v = [0.0] * self.dim
        for palabra in re.findall(r"\w+", texto.lower()):
            h = hashlib.blake2b(palabra.encode(), digest_size=8).digest()
            indice = int.from_bytes(h[:4], "big") % self.dim
            signo = 1.0 if h[4] % 2 else -1.0
            v[indice] += signo
        norma = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norma for x in v]

    def embed_passages(self, textos: list[str]) -> list[list[float]]:
        self.llamadas.append(("passages", len(textos)))
        return [self._vector(t) for t in textos]

    def embed_query(self, texto: str) -> list[float]:
        self.llamadas.append(("query", 1))
        return self._vector(texto)
