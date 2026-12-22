"""Orden de las paginas de un acta fotografiada.

Quien sube 15 fotos de un acta no las sube en orden: el movil las nombra como
quiere y el navegador las entrega como le parece. Aqui se propone un orden con
cuatro pistas, de mas a menos fiable:

1. El NUMERO DE PAGINA impreso en la cabecera o el pie ("3", "- 3 -", "3/5",
   "Pagina 3 de 5", "3. orria"), leido con OCR.
2. La CONTINUIDAD DEL TEXTO, que juzga la IA: una frase cortada al final de una
   foto sigue en otra, la portada (titulo, fecha, asistentes) va delante y las
   firmas detras. Ve tambien las otras pistas, para desempatar.
3. La HORA en que se hizo la foto (EXIF): quien fotografia un acta suele ir de
   la primera pagina a la ultima.
4. El NOMBRE del fichero (IMG_0012 < IMG_0013), en orden natural.

Los numeros de pagina mandan: la IA solo coloca las paginas sin numero, y si su
propuesta contradice los numeros se descarta. Sin IA (o si falla), las paginas
sin numero se colocan detras de la pagina numerada que las precede por hora o
por nombre.

El resultado es una PROPUESTA: la interfaz la ensena con miniaturas y el motivo
de cada posicion, y la persona la corrige arrastrando antes de unir.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from .. import config, ocr
from . import imagenes

log = logging.getLogger("labrag.ordenar")

# Para leer el numero de pagina no hace falta la resolucion del OCR final.
_LADO_OCR = 2200
_LADO_MINIATURA = 320
_LINEAS_CABECERA = 3
_LINEAS_PIE = 4
_CARACTERES_PARA_IA = 450

# --------------------------------------------------------- numero de pagina

_N = r"(\d{1,3})"
_PATRONES_PAGINA = [
    # "Página 3 de 5", "Pág. 3/5", "Page 3 of 5", "Hoja 3", "Folio 3"
    re.compile(
        rf"\b(?:p[áa]g(?:ina)?|page|hoja|folio|orrialdea|orria)\.?\s*{_N}"
        rf"(?:\s*(?:/|de|of|-)\s*{_N})?\b",
        re.I,
    ),
    # "3. orria", "3. orrialdea", "5etik 3. orria" (euskera: el numero delante)
    re.compile(rf"\b{_N}\s*\.?\s*(?:orria|orrialdea|or\.)(?!\w)", re.I),
    # "3/5", "3 / 5", "3 de 5" solos en la linea
    re.compile(rf"^\W*{_N}\s*(?:/|de|of)\s*{_N}\W*$", re.I),
    # Solo el numero: "3", "- 3 -", "[3]"
    re.compile(rf"^[\s\-–—.(\[]*{_N}[\s\-–—.)\]]*$"),
]


def numero_de_pagina(texto: str) -> tuple[int | None, int | None]:
    """(pagina, total) leidos en la cabecera o el pie, o (None, None).

    Solo se mira el principio y el final: un "3" suelto en mitad del texto es
    un dato del acta, no un numero de pagina.
    """
    lineas = [l.strip() for l in texto.splitlines() if l.strip()]
    candidatas = lineas[-_LINEAS_PIE:][::-1] + lineas[:_LINEAS_CABECERA]
    for linea in candidatas:
        if len(linea) > 60:  # una linea de texto corrido no es un pie
            continue
        for patron in _PATRONES_PAGINA:
            m = patron.search(linea)
            if not m:
                continue
            numero = int(m.group(1))
            total = int(m.group(2)) if m.lastindex and m.lastindex >= 2 and m.group(2) else None
            if not 1 <= numero <= 500 or (total and not numero <= total <= 500):
                continue
            # Un año ("2025") o una hora no son numeros de pagina: el patron
            # ya limita a 3 cifras, pero "17" en "17:30" pasaria.
            if re.search(r"\d[:h]\d", linea):
                continue
            return numero, total
    return None, None


# ------------------------------------------------------------------ analisis


@dataclass(slots=True)
class Foto:
    indice: int  # posicion en la que se subio
    nombre: str
    ruta: Path
    texto: str = ""
    pagina: int | None = None
    total: int | None = None
    tomada: object = None  # datetime | None
    miniatura: str = ""
    error: str | None = None
    motivo: str = ""
    seguro: bool = False
    extra: dict = field(default_factory=dict)


def _ejecutar(args: list[str]) -> subprocess.CompletedProcess:
    entorno = ocr._entorno()
    # Varias fotos en paralelo: cada tesseract con un hilo rinde mas que
    # cuatro peleandose por los mismos nucleos.
    entorno["OMP_THREAD_LIMIT"] = "1"
    return subprocess.run(
        ["tesseract", *args], capture_output=True, text=True, timeout=180, env=entorno
    )


def _leer(ruta_png: Path) -> tuple[str, float]:
    """Texto y confianza media (0-100) de tesseract sobre una imagen."""
    proceso = _ejecutar([str(ruta_png), "stdout", "-l", config.OCR_LANGS, "--psm", "3", "tsv"])
    if proceso.returncode != 0:
        raise RuntimeError((proceso.stderr or "tesseract fallo").strip()[:200])
    lineas: dict[tuple, list[str]] = {}
    confianzas = []
    for fila in proceso.stdout.splitlines()[1:]:
        campos = fila.split("\t")
        if len(campos) < 12 or not campos[11].strip():
            continue
        clave = tuple(int(c) for c in campos[1:5])  # pagina, bloque, parrafo, linea
        lineas.setdefault(clave, []).append(campos[11])
        if float(campos[10]) >= 0:
            confianzas.append(float(campos[10]))
    texto = "\n".join(" ".join(p) for _, p in sorted(lineas.items()))
    return texto, (sum(confianzas) / len(confianzas) if confianzas else 0.0)


def _giro_osd(ruta_png: Path) -> int | None:
    """Grados (sentido horario) que hay que girar la imagen para leerla, segun
    la deteccion de orientacion de tesseract. None si no se pudo decidir.

    Contar palabras no sirve para esto: el OCR de una pagina tumbada tambien
    devuelve "palabras", solo que sin sentido.
    """
    proceso = _ejecutar([str(ruta_png), "stdout", "--psm", "0"])
    giro = re.search(r"Rotate:\s*(\d+)", proceso.stdout)
    confianza = re.search(r"Orientation confidence:\s*([\d.]+)", proceso.stdout)
    if not giro or not confianza or float(confianza.group(1)) < 1.5:
        return None
    return int(giro.group(1)) % 360


def _miniatura(imagen) -> str:
    pequena = imagen.copy()
    pequena.thumbnail((_LADO_MINIATURA, _LADO_MINIATURA))
    buf = io.BytesIO()
    pequena.convert("RGB").save(buf, "JPEG", quality=70)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def analizar(foto: Foto) -> Foto:
    """OCR, numero de pagina, hora y miniatura de una foto."""
    foto.tomada = imagenes.fecha_toma(foto.ruta)
    temporal = Path(tempfile.mkdtemp(prefix="labrag-orden-"))
    try:
        imagen = imagenes.abrir(foto.ruta)
        foto.miniatura = _miniatura(imagen)
        gris = imagenes.reducir(imagen, _LADO_OCR).convert("L")
        png = temporal / "foto.png"
        gris.save(png)
        # El EXIF ya endereza la mayoria; esto cubre las fotos sin EXIF (o
        # escaneadas de lado). PIL gira en sentido antihorario: de ahi el signo.
        giro = _giro_osd(png)
        if giro is None:
            # Con poco texto la deteccion de orientacion no decide: se lee en
            # las cuatro posiciones y se queda la que tesseract lee con mas
            # confianza (una pagina tumbada da "palabras", pero con confianza
            # baja). Se para en cuanto una lectura es claramente buena.
            mejor_conf = -1.0
            for prueba in (0, 90, 270, 180):
                gris.rotate(-prueba, expand=True).save(png)
                texto, conf = _leer(png)
                if conf > mejor_conf:
                    mejor, mejor_conf, giro = texto, conf, prueba
                if conf >= 80:
                    break
        else:
            if giro:
                gris.rotate(-giro, expand=True).save(png)
            mejor, _ = _leer(png)
        if giro:
            imagen = imagen.rotate(-giro, expand=True)
            foto.miniatura = _miniatura(imagen)
            foto.extra["giro"] = giro
        foto.texto = mejor
        foto.pagina, foto.total = numero_de_pagina(mejor)
    except Exception as exc:
        log.warning("%s: no se pudo analizar (%s)", foto.nombre, exc)
        foto.error = str(exc)[:200]
    finally:
        shutil.rmtree(temporal, ignore_errors=True)
    return foto


def analizar_todas(fotos: list[Foto]) -> list[Foto]:
    if not shutil.which("tesseract"):
        raise RuntimeError("tesseract ez dago instalatuta: ezin dira orriak irakurri")
    hilos = max(1, min(4, (os.cpu_count() or 2) // 2, len(fotos)))
    with ThreadPoolExecutor(max_workers=hilos) as grupo:
        return list(grupo.map(analizar, fotos))


# --------------------------------------------------------------------- orden


def _natural(nombre: str) -> list:
    """IMG_2 antes que IMG_10."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", nombre)]


def _numeros_validos(fotos: list[Foto]) -> dict[int, int]:
    """indice -> pagina, solo para numeros que no se repiten.

    Dos fotos con el mismo numero (la misma pagina fotografiada dos veces, o
    un OCR que confunde 8 con 3) no aportan orden fiable: se ignoran las dos.
    """
    vistos: dict[int, list[int]] = {}
    for f in fotos:
        if f.pagina is not None:
            vistos.setdefault(f.pagina, []).append(f.indice)
    return {ind[0]: pag for pag, ind in vistos.items() if len(ind) == 1}


def orden_base(fotos: list[Foto]) -> tuple[list[Foto], str]:
    """Por hora de la foto si TODAS la tienen; si no, por nombre."""
    if fotos and all(f.tomada for f in fotos):
        return sorted(fotos, key=lambda f: (f.tomada, _natural(f.nombre))), "ordua"
    return sorted(fotos, key=lambda f: _natural(f.nombre)), "izena"


def orden_heuristico(fotos: list[Foto], numeros: dict[int, int]) -> tuple[list[Foto], str]:
    """Numeradas por su numero; las demas, tras la numerada que las precede."""
    base, motivo = orden_base(fotos)
    ancla = 0.0
    claves = {}
    for pos, f in enumerate(base):
        if f.indice in numeros:
            ancla = numeros[f.indice]
            claves[f.indice] = (ancla, 0, pos)
        else:
            claves[f.indice] = (ancla, 1, pos)
    return sorted(base, key=lambda f: claves[f.indice]), motivo


_PROMPT_IA = """\
Te paso las fotos de las paginas de UN documento (normalmente un acta de una \
reunion), desordenadas. De cada una tienes: el numero de pagina impreso si se \
leyo, la hora en que se hizo la foto, el nombre del fichero, y el principio y \
el final de su texto (leido con OCR, puede tener errores).

Devuelve el orden correcto de lectura. Criterios, por este orden:
1. Los numeros de pagina impresos mandan: respetalos siempre.
2. Continuidad del texto: si una pagina acaba a mitad de frase, de lista o de \
punto del orden del dia, la siguiente es la que lo continua. La primera pagina \
suele llevar el titulo, la fecha, el lugar y los asistentes; la ultima, el \
cierre ("se levanta la sesion", "bilera amaitu da") y las firmas.
3. La hora de la foto.
4. El nombre del fichero.

Responde SOLO con JSON, sin texto alrededor: {"orden": [ids en orden]}, con \
todos los ids exactamente una vez."""


def _resumen_para_ia(f: Foto) -> dict:
    texto = re.sub(r"[ \t]+", " ", f.texto).strip()
    return {
        "id": f.indice + 1,
        "pagina_impresa": f.pagina,
        "hora_foto": f.tomada.isoformat(sep=" ", timespec="seconds") if f.tomada else None,
        "fichero": f.nombre,
        "principio": texto[:_CARACTERES_PARA_IA],
        "final": texto[-_CARACTERES_PARA_IA:] if len(texto) > _CARACTERES_PARA_IA else "",
    }


def preguntar_ia(fotos: list[Foto]) -> list[int]:
    """Orden propuesto por la LLM, como lista de indices. Lanza si falla."""
    from ..generation import get_generator

    generador = get_generator()
    datos = json.dumps([_resumen_para_ia(f) for f in fotos], ensure_ascii=False)
    mensajes = [
        {"role": "system", "content": _PROMPT_IA},
        {"role": "user", "content": datos},
    ]
    sesion = "labrag-orden-" + hashlib.sha256(datos.encode()).hexdigest()[:20]
    # El modelo razona antes de contestar y el razonamiento sale de max_tokens.
    # Sin limitarlo, con 6 fotos gastaba los 4.000 tokens pensando y la
    # respuesta llegaba vacia (visto en produccion). Con esfuerzo bajo usa unos
    # cientos; si aun asi no contesta, segundo intento sin razonamiento.
    try:
        respuesta = generador.completar(
            mensajes, sesion, max_tokens=8000, extra={"reasoning_effort": "low"}
        )
    except ValueError as exc:
        log.warning("orden por IA: %s; se reintenta sin razonamiento", exc)
        respuesta = generador.completar(
            mensajes, sesion, max_tokens=2000, extra={"thinking": {"type": "disabled"}}
        )
    m = re.search(r"\{.*\}", respuesta, re.S)
    if not m:
        raise ValueError(f"la IA no devolvio JSON: {respuesta[:120]!r}")
    orden = [int(i) - 1 for i in json.loads(m.group(0))["orden"]]
    if sorted(orden) != sorted(f.indice for f in fotos):
        raise ValueError(f"la IA devolvio un orden incompleto o repetido: {orden}")
    return orden


def _respeta_numeros(orden: list[int], numeros: dict[int, int]) -> bool:
    paginas = [numeros[i] for i in orden if i in numeros]
    return paginas == sorted(paginas)


def ordenar(fotos: list[Foto], usar_ia: bool = True) -> dict:
    """Propone un orden. Devuelve las fotos ordenadas y como se decidio."""
    numeros = _numeros_validos(fotos)
    ia = {"used": False, "error": None}

    if fotos and len(numeros) == len(fotos):
        ordenadas = sorted(fotos, key=lambda f: numeros[f.indice])
        for f in ordenadas:
            f.motivo, f.seguro = "zenbakia", True
        return {"fotos": ordenadas, "ia": ia}

    ordenadas, motivo = orden_heuristico(fotos, numeros)
    if usar_ia and len(fotos) > 1:
        try:
            orden = preguntar_ia(fotos)
            if not _respeta_numeros(orden, numeros):
                raise ValueError("la propuesta de la IA contradice los numeros de pagina")
            por_indice = {f.indice: f for f in fotos}
            ordenadas, motivo = [por_indice[i] for i in orden], "ia"
            ia["used"] = True
        except Exception as exc:
            log.warning("orden por IA descartado: %s", exc)
            ia["error"] = str(exc)[:200]

    for f in ordenadas:
        if f.indice in numeros:
            f.motivo, f.seguro = "zenbakia", True
        else:
            f.motivo, f.seguro = motivo, False
    return {"fotos": ordenadas, "ia": ia}


def proponer(fotos: list[Foto], usar_ia: bool = True) -> dict:
    """Analiza y ordena. Es lo que llama la API."""
    resultado = ordenar(analizar_todas(fotos), usar_ia=usar_ia)
    return {
        "ai": resultado["ia"],
        "order": [
            {
                "index": f.indice,
                "name": f.nombre,
                "page": f.pagina,
                "of": f.total,
                "taken_at": f.tomada.isoformat(timespec="seconds") if f.tomada else None,
                "reason": f.motivo,
                "sure": f.seguro,
                "thumbnail": f.miniatura,
                "excerpt": re.sub(r"\s+", " ", f.texto).strip()[:140],
                "error": f.error,
                # Grados (horario) para enderezarla, si no lo hacia ya el EXIF.
                "rotation": f.extra.get("giro", 0),
            }
            for f in resultado["fotos"]
        ],
    }
