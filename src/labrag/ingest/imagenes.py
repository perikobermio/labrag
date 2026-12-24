"""Imagenes (fotos de paginas) como documentos.

Una foto no se indexa como imagen: se convierte en una pagina de PDF y sigue
el camino de cualquier escaneo (OCR con ocrmypdf, que anade la capa de texto
sin tocar la pagina). Asi un acta fotografiada con el movil acaba siendo un PDF
normal, con numero de pagina en las citas y enlace al original.

Por que pagina a pagina y no `Image.save(save_all=True)`: con 30 fotos de 12
megapixeles, tenerlas todas descomprimidas a la vez son ~1 GB de RAM; en el NAS
no hay. Cada foto se convierte sola y se unen los PDFs con pypdf.
"""
from __future__ import annotations

import datetime as dt
import logging
import shutil
import tempfile
from pathlib import Path

log = logging.getLogger("labrag.imagenes")

EXTENSIONES = {
    ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".bmp", ".heic", ".heif",
}

# Lado largo maximo. Una foto de movil tiene 4000-8000 px; para el OCR sobra
# con ~3500 (equivale a 300 ppp en A4) y el PDF pesa la cuarta parte.
LADO_MAXIMO = 3500
CALIDAD_JPEG = 85
# Pulgadas del lado largo de un A4: la foto se "imprime" a ese tamano, para que
# el PDF tenga paginas de tamano normal y el OCR reciba una resolucion creible.
_A4_LARGO = 11.69


def es_imagen(ruta: Path | str) -> bool:
    return Path(ruta).suffix.lower() in EXTENSIONES


def _registrar_heif() -> None:
    """Las fotos de iPhone vienen en HEIC; Pillow solo las abre con el plugin."""
    try:
        from pillow_heif import register_heif_opener

        register_heif_opener()
    except ImportError:  # sin el plugin, un .heic fallara al abrirse
        pass


def abrir(ruta: Path):
    """La imagen ya girada segun su EXIF y en RGB.

    El movil guarda la foto "de lado" y apunta en el EXIF como mostrarla; sin
    `exif_transpose` medio acta llegaria tumbada al OCR.
    """
    from PIL import Image, ImageOps

    if ruta.suffix.lower() in (".heic", ".heif"):
        _registrar_heif()
    imagen = Image.open(ruta)
    imagen = ImageOps.exif_transpose(imagen)
    if imagen.mode not in ("RGB", "L"):
        imagen = imagen.convert("RGB")
    return imagen


def reducir(imagen, lado: int = LADO_MAXIMO):
    if max(imagen.size) > lado:
        imagen = imagen.copy()
        imagen.thumbnail((lado, lado))
    return imagen


def fecha_toma(ruta: Path) -> dt.datetime | None:
    """Cuando se hizo la foto, segun su EXIF (DateTimeOriginal).

    Es la pista de orden mas fiable despues del numero de pagina: quien
    fotografia un acta suele hacerlo de la primera a la ultima.
    """
    try:
        from PIL import Image

        if ruta.suffix.lower() in (".heic", ".heif"):
            _registrar_heif()
        with Image.open(ruta) as imagen:
            exif = imagen.getexif()
        sub = exif.get_ifd(0x8769)  # Exif IFD: ahi esta DateTimeOriginal
        crudo = sub.get(36867) or sub.get(36868) or exif.get(306)
        if not crudo:
            return None
        fecha = dt.datetime.strptime(str(crudo).strip("\x00 ")[:19], "%Y:%m:%d %H:%M:%S")
        # Fracciones de segundo: con rafagas, varias fotos caen en el mismo
        # segundo y sin esto empatarian.
        fraccion = str(sub.get(37521) or "").strip("\x00 ")
        if fraccion.isdigit():
            fecha += dt.timedelta(seconds=float(f"0.{fraccion}"))
        return fecha
    except Exception as exc:  # EXIF ausente o roto: no es un error
        log.debug("%s: sin fecha EXIF (%s)", ruta.name, exc)
        return None


# Clave de los metadatos del PDF donde queda la fecha de las fotos unidas.
MARCA_FECHA_FOTO = "/LabragFotoFecha"


def a_pdf(ruta: Path, salida: Path, giro: int = 0) -> Path:
    """Una imagen -> un PDF de una pagina, sin capa de texto (eso es el OCR).

    `giro`: grados en sentido horario, para las fotos tumbadas sin EXIF que lo
    diga (los detecta ingest/ordenar.py al proponer el orden).
    """
    imagen = reducir(abrir(ruta))
    if giro % 360:
        imagen = imagen.rotate(-(giro % 360), expand=True)
    ppp = max(150, round(max(imagen.size) / _A4_LARGO))
    imagen.save(salida, "PDF", resolution=ppp, quality=CALIDAD_JPEG)
    return salida


def unir_en_pdf(rutas: list[Path], salida: Path, giros: list[int] | None = None) -> Path:
    """Varias imagenes -> un PDF, una pagina por imagen, en este orden.

    La fecha de creacion del PDF es la de la PRIMERA foto, no la de hoy: de
    ella sale la fecha del documento cuando el texto no trae ninguna.
    """
    from pypdf import PdfReader, PdfWriter

    temporal = Path(tempfile.mkdtemp(prefix="labrag-img-"))
    try:
        escritor = PdfWriter()
        for i, ruta in enumerate(rutas):
            giro = giros[i] if giros and i < len(giros) else 0
            pagina = a_pdf(ruta, temporal / f"{i:04d}.pdf", giro)
            escritor.append(PdfReader(str(pagina)))
        fechas = [f for f in (fecha_toma(r) for r in rutas) if f]
        if fechas:
            primera = min(fechas)
            escritor.add_metadata({
                "/CreationDate": primera.strftime("D:%Y%m%d%H%M%S"),
                # Marca propia: la fecha de creacion de un PDF no se usa como
                # fecha del documento (ver ingest/fechas.py), pero esta si,
                # porque es el dia en que se fotografio el acta.
                MARCA_FECHA_FOTO: primera.date().isoformat(),
            })
        with salida.open("wb") as fh:
            escritor.write(fh)
        return salida
    finally:
        shutil.rmtree(temporal, ignore_errors=True)
