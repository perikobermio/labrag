"""Fecha del documento, sacada del propio documento.

Orden de preferencia, de lo mas fiable a lo menos:

1. **texto**: la primera fecha escrita en el comienzo del documento. Es la del
   encabezado o la firma del acta ("Bilbao, 17 de junio de 2025", "2025eko
   ekainaren 17an", "17/06/2025").
2. **nombre**: una fecha en el nombre del fichero ("2025.06.17 NET akta.pdf",
   o la marca del escaner "doc00976320251106163703.pdf").
3. **foto**: si el documento es una foto, el dia en que se hizo (EXIF). Un
   acta se fotografia el dia de la reunion o poco despues.

Si nada de eso da fecha, el documento queda SIN fecha (la persona puede
ponerla desde el arbol). Ya no se usan la fecha de creacion del PDF/DOCX ni la
de modificacion en disco: son la del FICHERO, casi siempre el dia en que se
genero o se subio, no la del documento. El acta del 17/06/2025 traia
31/08/2026, y un acta de octubre subida en diciembre pasaba por la mas reciente
de todas. Como las respuestas priorizan lo mas reciente, una fecha de subida
disfrazada de fecha del documento es peor que no tener fecha.

Devuelve la fecha y de donde ha salido, para que la interfaz pueda decirlo.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
from pathlib import Path

from ..models import Page

log = logging.getLogger(__name__)

# Solo el principio del documento: la fecha del acta esta en el encabezado o
# en las primeras lineas. Mas adentro aparecen fechas citadas ("el acuerdo de
# 3 de marzo de 2019...") que no son la del documento.
CARACTERES_A_MIRAR = 3000
PAGINAS_A_MIRAR = 2

MESES_ES = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6,
    "julio": 7, "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10,
    "noviembre": 11, "diciembre": 12,
}
MESES_EU = {
    "urtarril": 1, "otsail": 2, "martxo": 3, "apiril": 4, "maiatz": 5,
    "ekain": 6, "uztail": 7, "abuztu": 8, "irail": 9, "urri": 10,
    "azaro": 11, "abendu": 12,
}
_ES = "|".join(MESES_ES)
_EU = "|".join(MESES_EU)

# Cada patron devuelve (anio, mes, dia) por grupos con nombre.
_PATRONES_TEXTO = [
    # 17 de junio de 2025 / 17 de junio del 2025
    re.compile(rf"\b(?P<d>\d{{1,2}})\s+de\s+(?P<mes_es>{_ES})\s+de(?:l)?\s+(?P<a>\d{{4}})\b", re.I),
    # 2025eko ekainaren 17an / 2025ko ekainaren 17a / 2025eko ekainaren 17(e)(t)an
    re.compile(rf"\b(?P<a>\d{{4}})(?:e)?ko\s+(?P<mes_eu>{_EU})(?:a|e)?ren\s+(?P<d>\d{{1,2}})", re.I),
    # 17/06/2025, 17-06-2025, 17.06.2025
    # Bordes: nada de digitos ni separadores pegados ("Ley 3/2015/1"), pero un
    # punto de final de frase si vale ("...el 17/06/2025.").
    re.compile(r"(?<![\d/-])(?<!\d\.)(?P<d>\d{1,2})[/.-](?P<m>\d{1,2})[/.-](?P<a>\d{4})(?![\d/-]|\.\d)"),
    # 2025/06/17, 2025-06-17, 2025.06.17
    re.compile(r"(?<![\d/-])(?<!\d\.)(?P<a>\d{4})[/.-](?P<m>\d{1,2})[/.-](?P<d>\d{1,2})(?![\d/-]|\.\d)"),
]

_PATRONES_NOMBRE = [
    re.compile(r"(?<!\d)(?P<a>(?:19|20)\d{2})[._ -](?P<m>\d{1,2})[._ -](?P<d>\d{1,2})(?!\d)"),
    re.compile(r"(?<!\d)(?P<d>\d{1,2})[._ -](?P<m>\d{1,2})[._ -](?P<a>(?:19|20)\d{2})(?!\d)"),
    # Marca de escaner pegada a otros digitos: ...20251106163703 -> 2025-11-06.
    # El mes y el dia se acotan en la propia expresion para no casar basura.
    re.compile(r"(?P<a>20\d{2})(?P<m>0[1-9]|1[0-2])(?P<d>0[1-9]|[12]\d|3[01])"),
]


def _valida(anio: int, mes: int, dia: int) -> dt.date | None:
    try:
        fecha = dt.date(anio, mes, dia)
    except ValueError:
        return None
    # Ni fechas absurdas ni futuras (con un margen por si el reloj va mal).
    if not (dt.date(1950, 1, 1) <= fecha <= dt.date.today() + dt.timedelta(days=31)):
        return None
    return fecha


def _de_match(m: re.Match) -> dt.date | None:
    g = m.groupdict()
    if g.get("mes_es"):
        mes = MESES_ES[g["mes_es"].lower()]
    elif g.get("mes_eu"):
        mes = MESES_EU[g["mes_eu"].lower()]
    else:
        mes = int(g["m"])
    return _valida(int(g["a"]), mes, int(g["d"]))


def _primera(texto: str, patrones: list[re.Pattern]) -> dt.date | None:
    """La fecha valida que aparece ANTES en el texto, sea cual sea el formato."""
    candidatas = []
    for patron in patrones:
        for m in patron.finditer(texto):
            if fecha := _de_match(m):
                candidatas.append((m.start(), fecha))
                break  # de cada patron basta la primera valida
    return min(candidatas)[1] if candidatas else None


def del_texto(pages: list[Page]) -> dt.date | None:
    inicio = "\n".join(p.content for p in pages[:PAGINAS_A_MIRAR])[:CARACTERES_A_MIRAR]
    return _primera(inicio, _PATRONES_TEXTO)


def del_nombre(nombre: str) -> dt.date | None:
    return _primera(Path(nombre).stem, _PATRONES_NOMBRE)


def de_metadatos(path: Path) -> dt.date | None:
    ext = path.suffix.lower()
    try:
        from . import imagenes

        if imagenes.es_imagen(path):
            # La fecha en que se hizo la foto: para un acta fotografiada el
            # mismo dia de la reunion, es la del documento.
            tomada = imagenes.fecha_toma(path)
            return tomada.date() if tomada else None
        if ext == ".pdf":
            from pypdf import PdfReader

            creada = (PdfReader(str(path)).metadata or {}).creation_date
            return creada.date() if creada else None
        if ext == ".docx":
            import docx

            creada = docx.Document(str(path)).core_properties.created
            # Word pone 1899/1900 o la fecha de la plantilla cuando no sabe.
            return creada.date() if creada and creada.year > 1980 else None
    except Exception as exc:  # metadatos rotos: no es motivo para fallar
        log.debug("%s: sin fecha en metadatos (%s)", path.name, exc)
    return None


def de_foto(path: Path) -> dt.date | None:
    """Dia en que se hizo la foto: EXIF de la imagen, o la marca que deja
    imagenes.unir_en_pdf en el PDF hecho con fotos al incorporarlas."""
    from . import imagenes

    if imagenes.es_imagen(path):
        return de_metadatos(path)
    if path.suffix.lower() != ".pdf":
        return None
    try:
        from pypdf import PdfReader

        valor = (PdfReader(str(path)).metadata or {}).get(imagenes.MARCA_FECHA_FOTO)
        return dt.date.fromisoformat(str(valor)) if valor else None
    except Exception as exc:  # metadatos rotos: no es motivo para fallar
        log.debug("%s: sin fecha de foto (%s)", path.name, exc)
        return None


def fecha_documento(path: Path, pages: list[Page]) -> tuple[dt.date | None, str | None]:
    """(fecha, origen). origen: texto | nombre | foto | None."""
    for origen, obtener in (
        ("texto", lambda: del_texto(pages)),
        ("nombre", lambda: del_nombre(path.name)),
        ("foto", lambda: de_foto(path)),
    ):
        if fecha := obtener():
            return fecha, origen
    return None, None
