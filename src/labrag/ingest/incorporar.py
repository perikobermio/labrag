"""Incorporacion desde la web: uno o varios ficheros -> UN documento.

Quien incorpora elige la carpeta de destino (una de las que ya hay en
DOCS_PATH), el nombre del fichero resultante y la fecha del documento. Si
sube varios, se unen en ese orden en un unico fichero:

    PDF + PDF          -> PDF   (pypdf; los escaneados pasan antes por OCR)
    fotos (+ PDF)      -> PDF   (una pagina por foto; ver ingest/imagenes.py
                                 y, para el orden, ingest/ordenar.py)
    DOCX + DOCX        -> DOCX  (docxcompose: conserva formato, tablas, imagenes)
    TXT/MD + TXT/MD    -> MD    (concatenados, con el nombre de cada parte)

Mezclar familias (un PDF con un DOCX) se rechaza: convertirlas a un formato
comun exigiria LibreOffice en la imagen, cientos de MB para un caso raro.

Despues, el fichero sigue el camino de siempre: `pipeline.ingest_file` lo lee,
aplica OCR si hace falta, lo trocea y lo deja listo para vectorizar.
"""
from __future__ import annotations

import logging
import re
import shutil
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .. import config, ocr
from . import imagenes, loaders
from .upload import RejectedUpload

log = logging.getLogger("labrag.incorporar")

FAMILIAS = {
    ".pdf": "pdf", ".docx": "docx", ".txt": "texto", ".md": "texto",
    # Una foto es una pagina escaneada: se une con PDFs y acaba en PDF.
    **{ext: "pdf" for ext in imagenes.EXTENSIONES},
}
EXTENSION_DE = {"pdf": ".pdf", "docx": ".docx", "texto": ".md"}

# Lo que un sistema de ficheros (o un recurso compartido SMB del NAS) no admite
# en un nombre, mas los caracteres de control.
_PROHIBIDOS = re.compile(r'[\x00-\x1f<>:"/\\|?*]+')


@dataclass(slots=True)
class Parte:
    """Un fichero subido, ya guardado en un temporal."""

    nombre: str
    ruta: Path
    giro: int = 0  # solo fotos: grados en sentido horario para enderezarla

    @property
    def extension(self) -> str:
        return Path(self.nombre).suffix.lower()


def nombre_limpio(nombre: str) -> str:
    """Nombre elegido por la persona, legible: con espacios y acentos.

    A diferencia de `upload.safe_name` (que hace slugs), aqui el nombre es el
    titulo con el que se vera el documento, asi que se respeta salvo lo que
    rompe el sistema de ficheros o permite salir de la carpeta.
    """
    limpio = unicodedata.normalize("NFC", nombre or "")
    limpio = _PROHIBIDOS.sub(" ", limpio)
    limpio = re.sub(r"\s+", " ", limpio).strip(" .")
    if not limpio:
        raise RejectedUpload("dokumentuaren izena hutsik dago")
    return limpio[:150]


def carpeta_destino(relativa: str | None) -> Path:
    """Una carpeta EXISTENTE dentro de DOCS_PATH ('' = la raiz)."""
    raiz = config.DOCS_PATH.resolve()
    destino = (raiz / (relativa or "").strip("/")).resolve()
    try:
        destino.relative_to(raiz)
    except ValueError:
        raise RejectedUpload("helburuko karpeta dokumentuen karpetatik kanpo dago")
    if not destino.is_dir():
        raise RejectedUpload(f"ez dago {relativa!r} karpetarik")
    return destino


def familia(partes: list[Parte]) -> str:
    if not partes:
        raise RejectedUpload("ez da fitxategirik aukeratu")
    familias = set()
    for p in partes:
        if p.extension not in FAMILIAS:
            raise RejectedUpload(
                f"{p.nombre}: hauek bakarrik onartzen dira: {', '.join(sorted(FAMILIAS))}"
            )
        familias.add(FAMILIAS[p.extension])
    if len(familias) > 1:
        raise RejectedUpload(
            "ezin dira mota desberdinetako fitxategiak batu "
            f"({', '.join(sorted(familias))}): batu PDFak eta irudiak, DOCXak "
            "bakarrik edo TXT/MDak bakarrik"
        )
    return familias.pop()


# --------------------------------------------------------------------- union


def _unir_pdf(partes: list[Parte], salida: Path) -> None:
    from pypdf import PdfWriter

    if all(imagenes.es_imagen(p.nombre) for p in partes):
        # Solo fotos: un PDF sin capa de texto, y el OCR lo hace el loader de
        # una sola pasada sobre el documento entero.
        imagenes.unir_en_pdf([p.ruta for p in partes], salida, [p.giro for p in partes])
        return

    escritor = PdfWriter()
    ocr_temporales: list[Path] = []
    convertidas = Path(tempfile.mkdtemp(prefix="labrag-img-"))
    try:
        # Mezcla de PDFs y fotos: cada foto pasa a ser un PDF de una pagina, y
        # como es un escaneo recibe OCR antes de unirse (ver _anadir_pdfs).
        partes = [
            Parte(p.nombre, imagenes.a_pdf(p.ruta, convertidas / f"{i:04d}.pdf", p.giro))
            if imagenes.es_imagen(p.nombre) else p
            for i, p in enumerate(partes)
        ]
        _anadir_pdfs(partes, escritor, ocr_temporales)
        with salida.open("wb") as fh:
            escritor.write(fh)
    finally:
        shutil.rmtree(convertidas, ignore_errors=True)
        for t in ocr_temporales:
            shutil.rmtree(t.parent, ignore_errors=True)


def _anadir_pdfs(partes: list[Parte], escritor, ocr_temporales: list[Path]) -> None:
    from pypdf import PdfReader

    for p in partes:
        origen = p.ruta
        # Un escaneo unido a un PDF digital quedaria por debajo del umbral de
        # "paginas sin texto" del loader y su contenido se perderia: se le da
        # capa de texto ANTES de unir. Con un solo fichero no hace falta, el
        # loader ya decide sobre el documento entero.
        if len(partes) > 1 and _es_escaneo(origen):
            try:
                origen = ocr.ocr_pdf(origen)
                ocr_temporales.append(origen)
                log.info("%s: OCR antes de unir", p.nombre)
            except ocr.OcrNoDisponible as exc:
                log.warning("%s: sin OCR antes de unir (%s)", p.nombre, exc)
        lector = PdfReader(str(origen))
        if lector.is_encrypted:
            raise RejectedUpload(f"{p.nombre}: PDFa pasahitzez babestuta dago")
        escritor.append(lector)


def _es_escaneo(ruta: Path) -> bool:
    paginas, total, _ = loaders._extraer_pdf(ruta)
    return loaders._sin_capa_de_texto(paginas, total)


def _unir_docx(partes: list[Parte], salida: Path) -> None:
    import docx
    from docxcompose.composer import Composer

    compositor = Composer(docx.Document(str(partes[0].ruta)))
    for p in partes[1:]:
        documento = docx.Document(str(p.ruta))
        # Cada parte empieza en pagina nueva, como si se hubiera impreso aparte.
        compositor.doc.add_page_break()
        compositor.append(documento)
    compositor.save(str(salida))


def _unir_texto(partes: list[Parte], salida: Path) -> None:
    trozos = []
    for p in partes:
        texto = p.ruta.read_text(encoding="utf-8", errors="replace").strip()
        # El nombre de cada parte como encabezado: el chunker corta por
        # encabezados markdown, asi que cada parte queda en su propia seccion.
        trozos.append(f"# {Path(p.nombre).stem}\n\n{texto}" if len(partes) > 1 else texto)
    salida.write_text("\n\n".join(trozos) + "\n", encoding="utf-8")


def destino_de(partes: list[Parte], nombre: str, carpeta: str | None) -> Path:
    """Ruta final, validando todo lo que se puede validar sin unir nada:
    tipos, carpeta, nombre y que no pise un fichero existente."""
    tipo = familia(partes)
    destino = carpeta_destino(carpeta) / (nombre_limpio(nombre) + EXTENSION_DE[tipo])
    if destino.exists():
        raise RejectedUpload(
            f"{destino.name} badago karpeta horretan: aukeratu beste izen bat"
        )
    return destino


def componer(partes: list[Parte], nombre: str, carpeta: str | None) -> Path:
    """Une las partes y deja el resultado en su sitio dentro de DOCS_PATH.

    Devuelve la ruta final. No ingiere: eso lo hace quien llama, para que el
    camino de lectura/OCR/troceado sea exactamente el del escaneo.
    """
    tipo = familia(partes)
    destino = destino_de(partes, nombre, carpeta)

    temporal = Path(tempfile.mkdtemp(prefix="labrag-union-"))
    try:
        resultado = temporal / destino.name
        if len(partes) == 1 and not imagenes.es_imagen(partes[0].nombre):
            # Uno solo: se guarda tal cual, sin reescribirlo. Si el nombre
            # elegido cambia la extension (.txt -> .md), da igual: es texto.
            shutil.copyfile(partes[0].ruta, resultado)
        elif tipo == "pdf":
            _unir_pdf(partes, resultado)
        elif tipo == "docx":
            _unir_docx(partes, resultado)
        else:
            _unir_texto(partes, resultado)

        limite = config.MAX_UPLOAD_MB * 1024 * 1024
        tamano = resultado.stat().st_size
        if tamano > limite:
            raise RejectedUpload(
                f"ondoriozko dokumentuak {tamano / 1024**2:.1f} MB ditu, eta "
                f"gehienez {config.MAX_UPLOAD_MB} MB onartzen dira"
            )
        # copy + unlink y no rename: el temporal y DOCS_PATH pueden estar en
        # sistemas de ficheros distintos (en Docker, siempre).
        shutil.copyfile(resultado, destino)
        log.info("incorporado %s (%s partes, %.1f MB)", destino, len(partes), tamano / 1024**2)
        return destino
    finally:
        shutil.rmtree(temporal, ignore_errors=True)
