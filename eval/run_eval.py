"""Evaluacion del retrieval: recall@k y MRR sobre preguntas reales.

    PYTHONPATH=src python eval/run_eval.py                  # los tres, k=5 y 10
    PYTHONPATH=src python eval/run_eval.py --k 8 --detalle
    PYTHONPATH=src python eval/run_eval.py --retriever hybrid --peso-vector 1.5

Mide LA RECUPERACION, no la redaccion: no llama a ninguna LLM y por tanto no
gasta cuota ni depende de la red. Si el fragmento correcto no llega, ninguna
LLM puede arreglarlo — y si llega y la respuesta es mala, el problema es otro.

recall@k: en que porcentaje de preguntas el fragmento correcto aparece entre
          los k primeros. Es la metrica que importa: es lo que la LLM va a ver.
MRR:      media de 1/puesto. Premia que aparezca arriba, no solo que aparezca.
"""
from __future__ import annotations

import argparse
import sys
import time
import unicodedata
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))

from labrag import config, db  # noqa: E402
from labrag.retrieval.hybrid import HybridRetriever  # noqa: E402
from labrag.retrieval.lexical import LexicalRetriever  # noqa: E402
from labrag.retrieval.vector import VectorRetriever  # noqa: E402

PREGUNTAS = RAIZ / "eval" / "questions.yaml"


def normalizar(texto: str) -> str:
    """Minusculas sin acentos: el convenio no es consistente con las tildes."""
    sin_tildes = "".join(
        c for c in unicodedata.normalize("NFD", texto.lower())
        if unicodedata.category(c) != "Mn"
    )
    return " ".join(sin_tildes.split())


def puesto(hits, esperado: str) -> int | None:
    """Puesto (1-based) del primer fragmento que contiene el texto esperado."""
    objetivo = normalizar(esperado)
    for i, hit in enumerate(hits, start=1):
        if objetivo in normalizar(hit.content):
            return i
    return None


def evaluar(retriever, casos: list[dict], k: int) -> dict:
    puestos: list[int | None] = []
    tiempos: list[float] = []
    for caso in casos:
        inicio = time.perf_counter()
        hits = retriever.search(caso["pregunta"], k=k)
        tiempos.append(time.perf_counter() - inicio)
        puestos.append(puesto(hits, caso["contiene"]))

    encontrados = [p for p in puestos if p]
    n = len(casos)
    return {
        "recall": len(encontrados) / n if n else 0.0,
        "mrr": sum(1 / p for p in encontrados) / n if n else 0.0,
        "puesto_medio": sum(encontrados) / len(encontrados) if encontrados else None,
        "ms": 1000 * sum(tiempos) / len(tiempos) if tiempos else 0.0,
        "puestos": puestos,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluacion del retrieval")
    parser.add_argument("--k", type=int, action="append", help="repetible (def. 5 y 10)")
    parser.add_argument(
        "--retriever", action="append", choices=["lexical", "vector", "hybrid"]
    )
    parser.add_argument("--detalle", action="store_true", help="tabla por pregunta")
    parser.add_argument("--peso-vector", type=float, help="sobrescribe el peso RRF")
    parser.add_argument("--fichero", default=str(PREGUNTAS))
    args = parser.parse_args(argv)

    ks = args.k or [5, 10]
    nombres = args.retriever or ["lexical", "vector", "hybrid"]
    if args.peso_vector is not None:
        config.HYBRID_WEIGHT_VECTOR = args.peso_vector

    casos = [c for c in yaml.safe_load(Path(args.fichero).read_text("utf-8"))
             if c.get("pregunta") and c.get("contiene")]
    if not casos:
        print("no hay preguntas en el fichero")
        return 1

    semillas = sum(1 for c in casos if c.get("semilla"))
    print(f"{len(casos)} preguntas ({semillas} semilla, {len(casos)-semillas} propias)")
    print(f"pesos RRF: lexico={config.HYBRID_WEIGHT_LEXICAL} "
          f"vector={config.HYBRID_WEIGHT_VECTOR}\n")

    with db.connect() as conn:
        constructores = {
            "lexical": lambda: LexicalRetriever(conn),
            "vector": lambda: VectorRetriever(conn),
            "hybrid": lambda: HybridRetriever(conn),
        }
        resultados: dict[tuple[str, int], dict] = {}
        for nombre in nombres:
            retriever = constructores[nombre]()
            for k in ks:
                resultados[(nombre, k)] = evaluar(retriever, casos, k)

        print(f"{'recuperador':<12}{'k':>4}{'recall':>9}{'MRR':>8}"
              f"{'puesto medio':>14}{'ms/consulta':>13}")
        print("-" * 60)
        for (nombre, k), r in resultados.items():
            medio = f"{r['puesto_medio']:.1f}" if r["puesto_medio"] else "-"
            print(f"{nombre:<12}{k:>4}{r['recall']:>8.0%}{r['mrr']:>8.2f}"
                  f"{medio:>14}{r['ms']:>12.0f}")

        if args.detalle:
            k = max(ks)
            print(f"\npuesto de cada pregunta (k={k}; '-' = no aparece)")
            print(f"{'pregunta':<52}" + "".join(f"{n[:7]:>9}" for n in nombres))
            for i, caso in enumerate(casos):
                fila = "".join(
                    f"{(resultados[(n, k)]['puestos'][i] or '-')!s:>9}" for n in nombres
                )
                print(f"{caso['pregunta'][:50]:<52}{fila}")

            perdidas = [
                c["pregunta"] for i, c in enumerate(casos)
                if all(resultados[(n, k)]["puestos"][i] is None for n in nombres)
            ]
            if perdidas:
                print(f"\nninguna pasada encuentra estas {len(perdidas)}:")
                for p in perdidas:
                    print(f"  · {p}")
                print("  (revisa si el texto de 'contiene' está bien copiado del "
                      "convenio antes de culpar al buscador)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
