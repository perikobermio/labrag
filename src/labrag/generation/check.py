"""Comprueba que la generacion esta bien configurada, sin gastar cuota.

    PYTHONPATH=src python -m labrag.generation.check
    PYTHONPATH=src python -m labrag.generation.check --modelos

Los catalogos de los planes gratuitos cambian sin avisar, asi que --modelos
pregunta al proveedor que puede usar tu clave de verdad.
"""
from __future__ import annotations

import argparse
import sys

from .. import config
from . import GeneratorUnavailable, describe, get_generator


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Diagnostico de la LLM")
    parser.add_argument(
        "--modelos", action="store_true", help="lista los modelos que admite la clave"
    )
    args = parser.parse_args(argv)

    estado = describe()
    print(f"LLM_PROVIDER = {config.LLM_PROVIDER}")
    if not estado["enabled"]:
        print(f"  NO disponible: {estado['reason']}")
        return 1

    gen = get_generator()
    print(f"  modelo   = {gen.model}")
    for atributo, etiqueta in (("base_url", "url"), ("provider", "proveedor")):
        if valor := getattr(gen, atributo, None):
            print(f"  {etiqueta:8} = {valor}")

    if args.modelos:
        if not hasattr(gen, "modelos"):
            print("  (este proveedor no expone catalogo de modelos)")
            return 0
        try:
            modelos = gen.modelos()
        except Exception as exc:
            from .openai_compatible import explicar_conexion

            print(f"  no se pudo listar modelos: {explicar_conexion(exc)}")
            return 1
        print(f"  modelos disponibles ({len(modelos)}):")
        for m in modelos:
            marca = " <-- configurado" if m == gen.model else ""
            print(f"    {m}{marca}")
        if gen.model not in modelos:
            print(
                f"\n  OJO: {gen.model!r} no aparece en la lista. Ajusta LLM_MODEL."
            )
            return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except GeneratorUnavailable as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
