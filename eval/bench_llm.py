"""Cronometra la generacion local con fragmentos reales del corpus.

    PYTHONPATH=src python eval/bench_llm.py "cambio de turno" --model llama3.2:3b

Mide lo que de verdad importa en RAG: cuanto tarda en DIGERIR el prompt (los
fragmentos) frente a cuanto tarda en escribir. En CPU lo primero domina, y es
lo que empeora al pasar de un sobremesa a un N100.

Este script esta pensado para ejecutarse tambien EN EL NAS: mismo corpus, mismo
modelo, y asi la decision se toma con numeros de la maquina real en lugar de
extrapolando.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from labrag import config, db  # noqa: E402
from labrag.generation.base import build_user_prompt  # noqa: E402
from labrag.generation.ollama_backend import OllamaGenerator  # noqa: E402
from labrag.retrieval.lexical import LexicalRetriever  # noqa: E402

PREGUNTAS = [
    "cambio de turno",
    "vacaciones",
    "permiso retribuido",
]


def medir(gen: OllamaGenerator, pregunta: str, hits: list) -> dict:
    prompt = build_user_prompt(pregunta, hits)
    inicio = time.perf_counter()
    primero = None
    trozos = []
    for trozo in gen.stream(pregunta, hits):
        if primero is None:
            primero = time.perf_counter() - inicio
        trozos.append(trozo)
    total = time.perf_counter() - inicio
    uso = gen.usage()
    salida = uso.get("output_tokens") or 0
    return {
        "pregunta": pregunta,
        "fragmentos": len(hits),
        "prompt_chars": len(prompt),
        "prompt_tokens": uso.get("input_tokens"),
        "salida_tokens": salida,
        # Tiempo hasta el primer token ~= digerir el prompt (prefill).
        "primer_token_s": round(primero or total, 2),
        "total_s": round(total, 2),
        "tokens_por_s": round(salida / max(total - (primero or 0), 0.01), 1),
        "respuesta": "".join(trozos).strip(),
    }


def calentar(gen: OllamaGenerator, hits: list) -> float:
    """Primera llamada: carga el modelo del disco a RAM.

    Sin esto la primera medida mezcla el arranque del modelo (segundos, o
    decenas de segundos en un disco lento) con el coste de digerir el prompt,
    que es lo que se quiere medir.
    """
    inicio = time.perf_counter()
    list(gen.stream("calentando", hits[:1]))
    return time.perf_counter() - inicio


def main() -> int:
    parser = argparse.ArgumentParser(description="Cronometro de la LLM local")
    parser.add_argument("preguntas", nargs="*", default=PREGUNTAS)
    parser.add_argument("--model", default=config.LLM_MODEL or "llama3.2:3b")
    parser.add_argument("--url", default=config.OLLAMA_URL)
    parser.add_argument("--k", type=int, default=config.LLM_TOP_K)
    parser.add_argument(
        "--muestra", action="store_true", help="imprime tambien las respuestas"
    )
    args = parser.parse_args()

    gen = OllamaGenerator(model=args.model, base_url=args.url)
    print(f"modelo={args.model} url={args.url} k={args.k} "
          f"num_ctx={config.OLLAMA_NUM_CTX} think={config.OLLAMA_THINK}\n")

    filas = []
    with db.connect() as conn:
        retriever = LexicalRetriever(conn)
        semilla = retriever.search(args.preguntas[0], k=1)
        if semilla:
            print(f"  (carga del modelo: {calentar(gen, semilla):.1f}s)")
        for pregunta in args.preguntas:
            hits = retriever.search(pregunta, k=args.k)
            if not hits:
                print(f"  (sin fragmentos para {pregunta!r}, se salta)")
                continue
            fila = medir(gen, pregunta, hits)
            filas.append(fila)
            print(
                f"  {fila['pregunta'][:28]:<30} "
                f"prompt={fila['prompt_tokens'] or '?':>5} tok  "
                f"1er token={fila['primer_token_s']:>6.2f}s  "
                f"total={fila['total_s']:>6.2f}s  "
                f"gen={fila['tokens_por_s']:>5.1f} tok/s"
            )
            if args.muestra:
                print(f"      → {fila['respuesta'][:200]}\n")

    if not filas:
        print("nada que medir: ¿hay documentos ingeridos?")
        return 1

    n = len(filas)
    print(
        f"\nmedia de {n}: primer token {sum(f['primer_token_s'] for f in filas)/n:.2f}s"
        f" · total {sum(f['total_s'] for f in filas)/n:.2f}s"
        f" · generación {sum(f['tokens_por_s'] for f in filas)/n:.1f} tok/s"
    )
    print(
        "\nEl 'primer token' es el coste de digerir los fragmentos: es lo que\n"
        "más empeora en una CPU pequeña. Ojo: Ollama reutiliza el prefijo del\n"
        "prompt entre consultas parecidas, así que la primera pregunta de cada\n"
        "tanda es la medida honesta."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
