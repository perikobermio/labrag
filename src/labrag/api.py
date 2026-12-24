"""API HTTP.

    uvicorn labrag.api:app --reload      (o `make serve`)

La forma de la respuesta de /search es la definitiva desde ya:

    {"query": ..., "retriever": "lexical", "answer": null, "chunks": [...]}

`answer` es null mientras no exista LLM (FASE 7). Cuando exista, se rellenara
ese mismo campo y el frontend no cambiara.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import shutil
import tempfile
import threading
from collections.abc import Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.request import pathname2url

import psycopg
from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
)
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from pydantic import BaseModel, Field

from . import cache, config, db, embeddings, followup, generation, ocr, trabajos
from .ingest import imagenes, incorporar, loaders, ordenar, scan, upload
from .ingest.pipeline import ingest_file
from .retrieval.base import Hit, mas_recientes_primero
from .retrieval.hybrid import HybridRetriever
from .retrieval.lexical import LexicalRetriever
from .retrieval.vector import VectorRetriever

log = logging.getLogger("labrag.api")

RETRIEVERS = {
    LexicalRetriever.name: LexicalRetriever,
    VectorRetriever.name: VectorRetriever,
    HybridRetriever.name: HybridRetriever,
}
# Configurable para poder comparar los tres sobre las mismas preguntas.
DEFAULT_RETRIEVER = config.RETRIEVER

STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.pool()  # falla rapido si no hay base de datos
    yield
    db.close_pool()


app = FastAPI(title="labrag", version="0.3.0", lifespan=lifespan)


def get_conn() -> Iterator[psycopg.Connection]:
    with db.pool().connection() as conn:
        yield conn


@app.get("/health")
def health(conn: psycopg.Connection = Depends(get_conn)) -> dict:
    docs = conn.execute("SELECT count(*) AS n FROM documents").fetchone()["n"]
    chunks = conn.execute("SELECT count(*) AS n FROM chunks").fetchone()["n"]
    return {
        "status": "ok",
        "documents": docs,
        "chunks": chunks,
        "retrievers": sorted(RETRIEVERS),
        "llm": generation.describe(),
        "embeddings": _estado_embeddings(conn),
        "ocr": ocr.comprobar(),
        "link_mode": config.DOCS_LINK_MODE,
        "retriever": DEFAULT_RETRIEVER,
        "docs_path": str(config.DOCS_PATH),
        "docs_path_display": config.docs_path_display(),
        "accepted": sorted(loaders.SUPPORTED),
        "max_upload_mb": config.MAX_UPLOAD_MB,
    }


# Un solo relleno de vectores a la vez: dos a la vez se pisarian el trabajo y
# cargarian dos veces el modelo en memoria.
_cerrojo_embed = threading.Lock()


def vectorizar_pendientes() -> None:
    """Vectoriza los fragmentos que aun no tienen vector.

    Se ejecuta en segundo plano despues de responder a una subida: vectorizar
    un documento largo tarda minutos y no puede bloquear la peticion HTTP.
    """
    if not _cerrojo_embed.acquire(blocking=False):
        log.info("ya hay un relleno de vectores en marcha; este se salta")
        return
    try:
        from .embed import rellenar

        hechos = rellenar(embeddings.get_embedder())
        if hechos:
            log.info("vectorizados %s fragmentos nuevos", hechos)
    except embeddings.EmbedderUnavailable as exc:
        # Sin modelo el documento sigue siendo consultable por texto; queda
        # pendiente y `make embed` lo recoge cuando el modelo este disponible.
        log.warning("no se pudieron vectorizar los fragmentos nuevos: %s", exc)
    except Exception:
        log.exception("fallo el relleno de vectores en segundo plano")
    finally:
        _cerrojo_embed.release()


def _estado_embeddings(conn: psycopg.Connection) -> dict:
    """Cuantos fragmentos tienen vector y con que modelo."""
    fila = conn.execute(
        "SELECT count(*) FILTER (WHERE embedding IS NOT NULL) AS con_vector, "
        "count(*) AS total, min(embed_model) AS modelo FROM chunks"
    ).fetchone()
    return {
        "enabled": bool(fila["con_vector"]),
        "provider": config.EMBED_PROVIDER,
        "model": fila["modelo"] or config.EMBED_MODEL,
        "dim": config.EMBED_DIM,
        "vectors": fila["con_vector"],
        "chunks": fila["total"],
        # Fragmentos ya troceados que todavia no tienen vector: encontrables
        # por texto, invisibles para la busqueda semantica.
        "pending": fila["total"] - fila["con_vector"],
    }


@app.post("/ingest", status_code=201)
async def ingest(
    tareas: BackgroundTasks,
    files: list[UploadFile] = File(..., description="documentos a incorporar"),
    doc_type: str | None = Form(None, description="convenio, manual..."),
    conn: psycopg.Connection = Depends(get_conn),
) -> dict:
    """Sube ficheros a DOCS_PATH y los deja consultables en el acto.

    El troceado y la busqueda por texto quedan listos al responder. La
    vectorizacion se lanza en segundo plano, porque en un documento largo tarda
    minutos: hasta que acaba, el documento se encuentra por texto pero no por
    significado. `/health` informa de cuantos fragmentos quedan pendientes.
    """
    resultados = []
    for subido in files:
        nombre = subido.filename or "(sin nombre)"
        try:
            destino = upload.save(await subido.read(), nombre, doc_type)
        except upload.RejectedUpload as exc:
            resultados.append({"file": nombre, "status": "rejected", "detail": str(exc)})
            continue

        estado = ingest_file(
            conn,
            destino,
            upload.safe_doc_type(doc_type),
            force=False,
            # Una subida duplicada se descarta; no se reubica el documento a la
            # copia recien guardada.
            relocate=False,
        )
        if estado == "failed":
            # No dejamos basura en disco si no se pudo extraer texto.
            destino.unlink(missing_ok=True)
            resultados.append({
                "file": nombre,
                "status": "failed",
                "detail": "no se pudo extraer texto (¿PDF escaneado, sin OCR?)",
            })
            continue
        if estado == "skipped":
            # Mismo contenido que un documento ya indexado: se descarta la copia.
            destino.unlink(missing_ok=True)

        resultados.append({
            "file": nombre,
            "status": estado,
            "stored_as": destino.name if estado == "ingested" else None,
        })

    if any(r["status"] == "ingested" for r in resultados):
        tareas.add_task(vectorizar_pendientes)

    pendientes = _estado_embeddings(conn)["pending"]
    return {"results": resultados, "pending_vectors": pendientes}


async def _guardar_subidas(
    files: list[UploadFile], temporal: Path
) -> list[incorporar.Parte]:
    """Guarda las subidas en `temporal`, a trozos y con el limite de tamano."""
    limite = config.MAX_UPLOAD_MB * 1024 * 1024
    partes = []
    for i, subido in enumerate(files):
        nombre = Path(subido.filename or f"parte-{i + 1}").name
        ruta = temporal / f"{i:03d}{Path(nombre).suffix.lower()}"
        tamano = 0
        with ruta.open("wb") as fh:
            # A trozos: un fichero de 100 MB no tiene por que caber en RAM.
            while trozo := await subido.read(1 << 20):
                tamano += len(trozo)
                if tamano > limite:
                    raise HTTPException(
                        413, f"{nombre} fitxategiak {config.MAX_UPLOAD_MB} MB-ko muga gainditzen du"
                    )
                fh.write(trozo)
        if not tamano:
            raise HTTPException(422, f"{nombre}: fitxategi hutsa")
        partes.append(incorporar.Parte(nombre=nombre, ruta=ruta))
    return partes


def _en_segundo_plano(trabajo: trabajos.Trabajo) -> dict:
    """Respuesta 202 de un trabajo lanzado: la web consulta GET /jobs/{id}."""
    return {"job": trabajo.id, "status": trabajo.estado, "poll": f"jobs/{trabajo.id}"}


@app.get("/jobs/{job_id}")
def estado_trabajo(job_id: str) -> dict:
    """Estado de un trabajo largo (incorporar, ordenar fotos).

    `status`: running | done | error. Con done, `result` es lo que habria
    devuelto la peticion sincrona; con error, `http_status` y `detail`.
    """
    trabajo = trabajos.obtener(job_id)
    if not trabajo:
        raise HTTPException(404, "ez da lan hori aurkitu (zerbitzaria berrabiarazi da?)")
    return trabajo.publico()


@app.post("/incorporate/order", status_code=202)
async def ordenar_fotos(
    files: list[UploadFile] = File(..., description="fotos de las paginas, en cualquier orden"),
    ai: bool = Query(True, description="usar la IA para las paginas sin numero"),
) -> dict:
    """Propone el orden de las paginas de un documento fotografiado.

    No guarda nada. Responde 202 con un trabajo: el OCR de cada foto son
    segundos, y con muchas fotos la peticion pasaria del minuto que aguantan
    algunos proxies. El resultado (en GET /jobs/{id}) es el orden, con
    `index` = posicion en la subida, el motivo de cada posicion y una
    miniatura. Ver `ingest/ordenar.py`.
    """
    temporal = Path(tempfile.mkdtemp(prefix="labrag-orden-"))
    try:
        partes = await _guardar_subidas(files, temporal)
        noimagen = [p.nombre for p in partes if not imagenes.es_imagen(p.nombre)]
        if noimagen:
            raise HTTPException(
                422, f"irudiak bakarrik ordena daitezke; hauek ez dira: {', '.join(noimagen)}"
            )
    except BaseException:
        shutil.rmtree(temporal, ignore_errors=True)
        raise

    fotos = [ordenar.Foto(indice=i, nombre=p.nombre, ruta=p.ruta) for i, p in enumerate(partes)]

    def trabajo(t: trabajos.Trabajo) -> dict:
        t.fase = "irakurtzen"
        try:
            return ordenar.proponer(fotos, ai)
        except RuntimeError as exc:
            raise trabajos.FalloTrabajo(503, str(exc))
        finally:
            shutil.rmtree(temporal, ignore_errors=True)

    return _en_segundo_plano(trabajos.lanzar("orden", trabajo))


@app.post("/incorporate", status_code=202)
async def incorporar_documento(
    files: list[UploadFile] = File(..., description="uno o varios; se unen en este orden"),
    folder: str = Form("", description="carpeta de destino dentro de DOCS_PATH; '' = raiz"),
    name: str = Form(..., description="nombre del fichero resultante, sin extension"),
    rotations: str = Form(
        "", description="JSON: grados (horario) para enderezar cada fichero, en el orden de files"
    ),
) -> dict:
    """Une los ficheros en UN documento, lo guarda donde se indique y lo ingiere.

    Lo que se puede comprobar al momento (tipos, carpeta, nombre, que no
    exista) se comprueba aqui y falla con 422. Lo que tarda (unir, OCR,
    troceado) va en un trabajo: responde 202 y el resultado se consulta en
    GET /jobs/{id}. Visto en produccion: con el OCR dentro de la peticion, un
    proxy corto la conexion al minuto aunque el documento se indexo bien.

    La fecha del documento no se pide: se saca del propio documento (ver
    `ingest/fechas.py`) y se puede corregir despues con PATCH /documents/{id}.
    La vectorizacion va despues, tambien en segundo plano.
    """
    temporal = Path(tempfile.mkdtemp(prefix="labrag-subida-"))
    try:
        partes = await _guardar_subidas(files, temporal)
        try:
            giros = json.loads(rotations) if rotations.strip() else []
        except ValueError:
            raise HTTPException(422, "rotations ez da JSON zerrenda bat")
        for parte, giro in zip(partes, giros if isinstance(giros, list) else []):
            if isinstance(giro, int) and giro % 90 == 0:
                parte.giro = giro % 360
        try:
            incorporar.destino_de(partes, name, folder)
        except upload.RejectedUpload as exc:
            raise HTTPException(422, str(exc))
    except BaseException:
        shutil.rmtree(temporal, ignore_errors=True)
        raise

    def trabajo(t: trabajos.Trabajo) -> dict:
        try:
            t.fase = "batzen"
            try:
                destino = incorporar.componer(partes, name, folder)
            except upload.RejectedUpload as exc:
                raise trabajos.FalloTrabajo(422, str(exc))
            except Exception as exc:
                # Un PDF corrupto hace fallar a pypdf con cualquier excepcion.
                log.warning("no se pudo componer %s: %s", name, exc)
                raise trabajos.FalloTrabajo(422, f"ezin izan dira fitxategiak batu: {exc}")
        finally:
            shutil.rmtree(temporal, ignore_errors=True)

        t.fase = "indexatzen"
        with db.pool().connection() as conn:
            resultado = _ingerir_incorporado(conn, destino)
        if resultado["status"] != "skipped":
            t.fase = "bektorizatzen"
            # Ya con la respuesta lista: la vectorizacion no hace esperar.
            threading.Thread(target=vectorizar_pendientes, daemon=True).start()
        return resultado

    return _en_segundo_plano(trabajos.lanzar("incorporar", trabajo, exito=201))


def _ingerir_incorporado(conn: psycopg.Connection, destino: Path) -> dict:
    estado = ingest_file(
        conn,
        destino,
        scan.tipo_por_carpeta(destino, config.DOCS_PATH),
        force=False,
        relocate=False,
    )
    relativa = config.ruta_guardada(destino)
    if estado == "failed":
        destino.unlink(missing_ok=True)
        raise trabajos.FalloTrabajo(
            422, "ezin izan da dokumentuko testua atera (eskaneatua eta OCRrik gabe?)"
        )
    if estado == "skipped":
        # Mismo contenido que algo ya indexado: la copia sobra.
        existente = conn.execute(
            "SELECT source_path FROM documents WHERE sha256 = %s",
            (loaders.sha256_file(destino),),
        ).fetchone()
        destino.unlink(missing_ok=True)
        donde = _ruta_relativa(existente["source_path"]) if existente else "indizean"
        return {
            "status": "skipped",
            "path": relativa,
            "detail": f"eduki hori lehendik dago hemen: {donde}",
        }
    doc = conn.execute(
        "SELECT id, title, page_count, document_date, ingested_at, "
        "meta->>'date_source' AS date_source, "
        "(SELECT count(*) FROM chunks c WHERE c.document_id = d.id) AS chunks "
        "FROM documents d WHERE source_path = %s",
        (relativa,),
    ).fetchone()
    return {"status": estado, "path": relativa, "document": doc}


def _vectorizar_devolviendo_cuenta() -> int:
    """Rellena vectores y devuelve cuantos, para el estado del escaneo."""
    from .embed import rellenar

    try:
        return rellenar(embeddings.get_embedder())
    except embeddings.EmbedderUnavailable as exc:
        log.warning("no se pudieron vectorizar los fragmentos nuevos: %s", exc)
        return 0


def _escanear_en_segundo_plano() -> None:
    # El mismo cerrojo que la subida: un solo relleno de vectores a la vez.
    with _cerrojo_embed:
        scan.escanear(vectorizar=_vectorizar_devolviendo_cuenta)


@app.post("/scan", status_code=202)
def escanear(tareas: BackgroundTasks) -> dict:
    """Recorre DOCS_PATH e incorpora lo que no esté indexado.

    Responde de inmediato (202) y trabaja en segundo plano: un escaneo de una
    carpeta grande son minutos. El avance se consulta en `GET /scan`.
    """
    if scan.estado()["running"]:
        raise HTTPException(409, "eskaneatze bat abian dago dagoeneko")
    tareas.add_task(_escanear_en_segundo_plano)
    return {"started": True, "path": str(config.DOCS_PATH)}


@app.get("/scan")
def estado_escaneo() -> dict:
    """Avance del escaneo en curso, o resultado del último."""
    return scan.estado()


@app.delete("/cache")
def vaciar_cache(conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """Borra las respuestas guardadas. Normalmente no hace falta: la clave
    incluye el estado del corpus y se invalidan solas."""
    return {"deleted": cache.vaciar(conn)}


class CambiosDocumento(BaseModel):
    # Obligatorio pero admite null: null = "no se sabe la fecha".
    document_date: dt.date | None = Field(..., description="fecha del documento")


@app.patch("/documents/{document_id}")
def editar_documento(
    document_id: int,
    cambios: CambiosDocumento,
    conn: psycopg.Connection = Depends(get_conn),
) -> dict:
    """Corrige la fecha del documento (la de los metadatos no siempre acierta)."""
    row = conn.execute(
        "UPDATE documents SET document_date = %s, "
        "meta = meta || '{\"date_source\": \"manual\"}' WHERE id = %s "
        "RETURNING id, document_date, meta->>'date_source' AS date_source",
        (cambios.document_date, document_id),
    ).fetchone()
    if not row:
        raise HTTPException(404, f"ez da {document_id} dokumentua aurkitu")
    conn.commit()
    return row


@app.delete("/documents/{document_id}")
def borrar_documento(
    document_id: int, conn: psycopg.Connection = Depends(get_conn)
) -> dict:
    """Quita el documento del indice. El fichero original NO se borra."""
    row = conn.execute(
        "DELETE FROM documents WHERE id = %s RETURNING title, source_path",
        (document_id,),
    ).fetchone()
    if not row:
        raise HTTPException(404, f"ez da {document_id} dokumentua aurkitu")
    conn.commit()
    return {
        "deleted": document_id,
        "title": row["title"],
        "file_kept_at": config.ruta_visible(row["source_path"]),
    }


@app.get("/search")
def search(
    q: str = Query(..., min_length=1, description="pregunta del usuario"),
    k: int = Query(5, ge=1, le=50),
    doc_type: str | None = Query(None, description="convenio, manual..."),
    retriever: str = Query(DEFAULT_RETRIEVER),
    include_superseded: bool = Query(False),
    documents: list[int] | None = Query(
        None, description="buscar solo en estos documentos (repetible: ?documents=3&documents=7)"
    ),
    folders: list[str] | None = Query(
        None,
        description="ademas, todos los documentos de estas carpetas (relativas a "
        "DOCS_PATH, con sus subcarpetas; repetible). Se resuelven en cada consulta: "
        "lo que se suba despues a la carpeta tambien entra",
    ),
    conn: psycopg.Connection = Depends(get_conn),
) -> dict:
    if retriever not in RETRIEVERS:
        raise HTTPException(
            400, f"retriever desconocido: {retriever}; hay {sorted(RETRIEVERS)}"
        )
    hits: list[Hit] = _recuperar(
        conn, q, k, doc_type, retriever, include_superseded=include_superseded,
        documents=_alcance(conn, documents, folders),
    )
    log.info("q=%r retriever=%s resultados=%s", q, retriever, len(hits))
    return {
        "query": q,
        "retriever": retriever,
        "answer": None,  # FASE 7
        "chunks": [h.to_dict() | {"citation": h.citation} for h in hits],
    }


def _intercalar(primeros: list[Hit], segundos: list[Hit], k: int) -> list[Hit]:
    """Mezcla dos listas de resultados alternando, sin repetir fragmentos."""
    salida: list[Hit] = []
    vistos: set[int] = set()
    for par in zip(primeros + [None] * len(segundos), segundos + [None] * len(primeros)):
        for hit in par:
            if hit is not None and hit.chunk_id not in vistos and len(salida) < k:
                vistos.add(hit.chunk_id)
                salida.append(hit)
    return salida


def _alcance(
    conn: psycopg.Connection, documents: list[int] | None, folders: list[str] | None
) -> list[int] | None:
    """Documentos en los que buscar: los elegidos mas los de las carpetas.

    None = todos. Una lista VACIA (carpeta sin documentos) no es "todos": la
    busqueda no devuelve nada, que es lo que se ha pedido.
    """
    if not documents and not folders:
        return None
    ids = set(documents or [])
    prefijos = [c.strip("/") + "/" for c in folders or [] if c.strip("/")]
    if prefijos:
        for fila in conn.execute("SELECT id, source_path FROM documents").fetchall():
            if _ruta_relativa(fila["source_path"]).startswith(tuple(prefijos)):
                ids.add(fila["id"])
    return sorted(ids)


def _recuperar(
    conn: psycopg.Connection,
    q: str,
    k: int,
    doc_type: str | None,
    retriever: str,
    include_superseded: bool = False,
    documents: list[int] | None = None,
) -> list[Hit]:
    if retriever not in RETRIEVERS:
        raise HTTPException(
            400, f"retriever desconocido: {retriever}; hay {sorted(RETRIEVERS)}"
        )
    try:
        return RETRIEVERS[retriever](conn).search(
            q,
            k=k,
            doc_type=doc_type,
            include_superseded=include_superseded,
            documents=documents,
        )
    except embeddings.EmbedderUnavailable as exc:
        # La busqueda hibrida degrada sola a lexica; solo el recuperador
        # vectorial puro no tiene alternativa.
        raise HTTPException(503, f"búsqueda semántica no disponible: {exc}") from exc


class TurnoPrevio(BaseModel):
    """Un turno anterior, tal y como lo manda el navegador."""

    q: str = Field(..., max_length=2000)
    a: str = Field("", max_length=20000)
    # Documentos en los que se basó esa respuesta. Sirven para acotar la
    # búsqueda cuando la pregunta siguiente solo habla de ella ("resúmemelo").
    docs: list[int] = Field(default_factory=list, max_length=20)


class Conversacion(BaseModel):
    history: list[TurnoPrevio] = Field(default_factory=list, max_length=50)


@app.post("/ask")
def ask(
    q: str = Query(..., min_length=1),
    k: int | None = Query(None, ge=1, le=20),
    doc_type: str | None = Query(None),
    retriever: str = Query(DEFAULT_RETRIEVER),
    stream: bool = Query(True, description="respuesta incremental por SSE"),
    nocache: bool = Query(False, description="ignora la caché y regenera"),
    documents: list[int] | None = Query(
        None,
        description="preguntar solo a estos documentos (repetible). Los elige la "
        "persona en la interfaz y mandan sobre la acotacion automatica",
    ),
    folders: list[str] | None = Query(
        None,
        description="ademas, todos los documentos de estas carpetas (relativas a "
        "DOCS_PATH, con sus subcarpetas; repetible). Se resuelven en cada consulta: "
        "lo que se suba despues a la carpeta tambien entra",
    ),
    conversacion: Conversacion | None = None,
    conn: psycopg.Connection = Depends(get_conn),
):
    """Recupera fragmentos y los hace redactar por la LLM configurada.

    La respuesta lleva SIEMPRE los fragmentos usados: la redaccion es un extra
    sobre ellos, no un sustituto. Si no hay LLM, devuelve 503 y el frontend
    sigue funcionando contra /search.
    """
    try:
        generador = generation.get_generator()
    except generation.GeneratorUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc

    tope = k or config.LLM_TOP_K

    # El historial lo manda el cliente: la API no guarda sesiones, asi que dos
    # pestanias o dos personas no se pisan la conversacion.
    historial = generation.recortar_historial(
        [generation.Turno(t.q, t.a) for t in (conversacion.history if conversacion else [])]
    )
    # Para BUSCAR se usa la pregunta ampliada si es de seguimiento; a la LLM se
    # le manda la original, que es lo que la persona escribio.
    consulta = followup.consulta_para_buscar(q, historial)

    # Si la pregunta solo habla de la respuesta anterior ("resúmemelo"), se
    # busca DENTRO de los documentos de esa respuesta. Sin esto, la mitad de
    # los fragmentos venían de otros documentos y el modelo no podía resumir.
    documentos = None
    if conversacion and conversacion.history and followup.solo_sobre_lo_anterior(q):
        documentos = conversacion.history[-1].docs or None
    if documents or folders:
        # Elegidos a mano en la interfaz ("galdetu dokumentu honi" o una
        # carpeta entera): mandan sobre la acotacion automatica.
        documentos = _alcance(conn, documents, folders)

    # Cache: la URL lleva la pregunta, asi que un F5 relanzaba la consulta y
    # gastaba cuota. La clave incluye el estado del corpus, de modo que al
    # ingerir o re-vectorizar algo las respuestas se regeneran solas.
    clave = cache.clave(
        conn, q, k=tope, retriever=retriever, doc_type=doc_type,
        modelo=generador.model,
        # Acotar a unos documentos cambia la respuesta: forma parte de la clave.
        documentos="*" if documentos is None else ",".join(map(str, documentos)),
        # El historial entra en la clave: la misma pregunta con otro contexto
        # merece otra respuesta.
        historial="|".join(f"{t.pregunta}>{t.respuesta[:80]}" for t in historial),
    )
    if not nocache and (guardada := cache.leer(conn, clave)):
        cuerpo = guardada | {"cached": True}
        return _sse(iter(()), cuerpo) if stream else cuerpo

    hits = _recuperar(conn, consulta, tope, doc_type, retriever, documents=documentos)
    if consulta != q and followup.aporta_terminos(q):
        # Seguimiento que trae un tema PROPIO ("y alguna propuesta de año
        # sabático?"): buscar solo la consulta ampliada dejaba fuera el tema
        # nuevo, porque las palabras de la pregunta anterior (de un convenio
        # de miles de fragmentos) copaban los puestos. Caso real: un documento
        # recien subido sobre el año sabatico no salia. Se busca tambien la
        # pregunta tal cual y se intercalan, empezando por ella.
        propios = _recuperar(conn, q, tope, doc_type, retriever, documents=documentos)
        hits = _intercalar(propios, hits, tope)
    # La IA lee primero lo mas reciente (fecha interna del acta): ante dos
    # versiones de lo mismo, la respuesta parte de la ultima.
    hits = mas_recientes_primero(hits)

    if not hits:
        # Sin fragmentos no se llama al modelo: no hay nada sobre lo que
        # anclarse y una respuesta seria pura invencion.
        cuerpo = {
            "query": q,
            "retriever": retriever,
            "answer": None,
            "chunks": [],
            "citations": [],
            "invalid_markers": [],
            "llm": {"provider": generador.provider, "model": generador.model},
            "note": "sin fragmentos relevantes: no se ha consultado a la LLM",
            "search_query": consulta if consulta != q else None,
            "history_turns": len(historial),
            "scoped_to_documents": documentos,
            "cached": False,
        }
        return _sse(iter(()), cuerpo) if stream else cuerpo

    payload_chunks = [h.to_dict() | {"citation": h.citation} for h in hits]

    def finalizar(texto: str) -> dict:
        # Se normalizan las variantes de cita (【1†...】 y similares) a [n]:
        # el contenido no se toca, solo la notación de las referencias.
        texto = generation.normalize_markers(texto)
        citas, invalidas = generation.resolve_citations(texto, hits)
        if invalidas:
            log.warning("q=%r: el modelo cito fragmentos inexistentes %s", q, invalidas)
        payload = {
            "query": q,
            "retriever": retriever,
            "answer": texto,
            "chunks": payload_chunks,
            "citations": [c.to_dict() for c in citas],
            "invalid_markers": invalidas,
            "llm": {
                "provider": generador.provider,
                "model": generador.model,
                **generador.usage(),
            },
            "cached": False,
            # Si la busqueda se amplio por ser una pregunta de seguimiento, se
            # dice: es informacion util para entender un resultado raro.
            "search_query": consulta if consulta != q else None,
            "history_turns": len(historial),
            # Si la búsqueda se limitó al documento anterior, se dice.
            "scoped_to_documents": documentos,
        }
        # No se guardan respuestas vacias ni las que citan fragmentos
        # inexistentes: cachear una respuesta sospechosa la perpetuaria.
        if texto.strip() and not invalidas:
            cache.guardar(conn, clave, q, payload, generador.model)
        return payload

    if not stream:
        # En streaming el fallo viaja como evento `error`; aqui hay que
        # traducirlo a un codigo HTTP en vez de dejar un 500 pelado, que con un
        # limite de cuota alcanzado no dice nada.
        try:
            texto = "".join(generador.stream(q, hits, historial))
        except Exception as exc:
            detalle = str(exc)
            estado = 429 if "429" in detalle or "limite" in detalle.lower() else 502
            log.warning("la generacion fallo (%s): %s", estado, detalle)
            raise HTTPException(estado, detalle) from exc
        return finalizar(texto)

    return _sse(
        generador.stream(q, hits, historial),
        None,
        finalizar,
        payload_chunks,
        generador,
    )


def _quien_contesta(generador) -> dict:
    """Proveedor y modelo que estan atendiendo esta consulta."""
    return {
        "provider": getattr(generador, "provider", "?"),
        "model": getattr(generador, "model", "?"),
    }


def _sse(
    trozos,
    cuerpo_fijo: dict | None = None,
    finalizar=None,
    chunks: list | None = None,
    generador=None,
) -> StreamingResponse:
    """Envuelve la generacion en Server-Sent Events.

    Orden de los eventos: `chunks` (los fragmentos, disponibles de inmediato),
    luego N eventos `delta` con el texto, y por ultimo `done` con el payload
    completo. Asi la interfaz puede pintar las citas antes de que el modelo
    termine de escribir, que en CPU importa.
    """

    def sse(evento: str, datos: dict) -> str:
        return f"event: {evento}\ndata: {json.dumps(datos)}\n\n"

    def generar():
        if cuerpo_fijo is not None:
            yield sse("done", cuerpo_fijo)
            return
        yield sse("chunks", {"chunks": chunks})
        partes = []
        try:
            for trozo in trozos:
                if not partes and generador is not None:
                    # Se anuncia el modelo ya, sin esperar al `done`, para que
                    # la interfaz etiquete la respuesta desde que empieza a
                    # escribirse.
                    yield sse("provider", _quien_contesta(generador))
                partes.append(trozo)
                yield sse("delta", {"text": trozo})
            # finalizar (citas, cache) va DENTRO del try: si fallara fuera, la
            # excepcion cortaria la respuesta a medias y el navegador solo
            # veria un "Error in input stream" sin explicacion.
            final = finalizar("".join(partes))
        except Exception as exc:  # el error llega al navegador, no se traga
            log.exception("fallo la generacion")
            yield sse("error", {"detail": str(exc) or type(exc).__name__})
            return
        yield sse("done", final)

    return StreamingResponse(
        generar(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _ruta_relativa(source_path: str) -> str:
    """Ruta del documento dentro de DOCS_PATH, para poder mostrarla en arbol.

    Si el fichero esta fuera de DOCS_PATH (ingerido antes de cambiarla, o desde
    otro sitio), se devuelve solo el nombre: no tiene sitio en el arbol.
    """
    if not Path(source_path).is_absolute():
        return source_path
    try:
        return str(Path(source_path).resolve().relative_to(config.DOCS_PATH))
    except (ValueError, OSError):
        return Path(source_path).name


@app.get("/documents")
def documents(conn: psycopg.Connection = Depends(get_conn)) -> dict:
    rows = conn.execute(
        """
        SELECT d.id, d.title, d.doc_type, d.page_count, d.source_path,
               d.ingested_at, d.document_date,
               d.meta->>'date_source' AS date_source,
               (d.meta ? 'superseded') AS superseded,
               (d.meta ? 'ocr') AS ocr,
               (SELECT count(*) FROM chunks c WHERE c.document_id = d.id) AS chunks
          FROM documents d
         ORDER BY d.source_path
        """
    ).fetchall()
    for fila in rows:
        guardada = fila.pop("source_path")
        fila["path"] = _ruta_relativa(guardada)
        absoluta = config.ruta_visible(guardada)
        fila["local_path"] = absoluta
        fila["file_url"] = "file://" + pathname2url(absoluta)
    return {
        "documents": rows,
        "root": config.docs_path_display(),
        "link_mode": config.DOCS_LINK_MODE,
    }


@app.get("/documents/tree")
def arbol_documentos(conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """La carpeta de documentos TAL CUAL esta en disco, cruzada con el indice.

    Lista todo lo que hay (tambien lo no admitido o aun sin indexar), para que
    el panel refleje la carpeta de origen y no solo lo que ya esta en la base.
    Las rutas son relativas a DOCS_PATH; `root` es la ruta de la carpeta vista
    desde fuera del contenedor, que es la que se muestra.
    """
    indexados = {d["path"]: d for d in documents(conn)["documents"]}
    raiz = config.DOCS_PATH
    nodos: list[dict] = []
    vistos: set[str] = set()

    if raiz.is_dir():
        # followlinks=False: un enlace simbolico no saca el recorrido de la
        # carpeta. Los ocultos (.DS_Store, .~lock...) no son documentos.
        for actual, dirs, files in os.walk(raiz, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            base = Path(actual)
            rel_dir = base.relative_to(raiz).as_posix()
            if rel_dir != ".":
                nodos.append({"path": rel_dir, "kind": "dir"})
            for nombre in sorted(files):
                if nombre.startswith("."):
                    continue
                fichero = base / nombre
                rel = fichero.relative_to(raiz).as_posix()
                try:
                    info = fichero.stat()
                except OSError:
                    continue
                vistos.add(rel)
                nodos.append({
                    "path": rel,
                    "kind": "file",
                    "size": info.st_size,
                    "mtime": info.st_mtime,
                    "supported": fichero.suffix.lower() in loaders.SUPPORTED,
                    "on_disk": True,
                    "doc": indexados.get(rel),
                })

    # Lo indexado que ya no esta en la carpeta: sigue siendo consultable, asi
    # que se muestra, marcado, en lugar de desaparecer del panel.
    for ruta, doc in indexados.items():
        if ruta not in vistos:
            nodos.append({
                "path": ruta,
                "kind": "file",
                "size": None,
                "mtime": None,
                "supported": True,
                "on_disk": False,
                "doc": doc,
            })

    return {
        "root": config.docs_path_display(),
        "exists": raiz.is_dir(),
        "nodes": nodos,
        "link_mode": config.DOCS_LINK_MODE,
    }


@app.get("/documents/{document_id}")
def document(
    document_id: int,
    page: int | None = Query(None, ge=1, description="devuelve el texto de la pagina"),
    conn: psycopg.Connection = Depends(get_conn),
) -> dict:
    doc = conn.execute(
        "SELECT id, source_path, title, doc_type, page_count, char_count, meta, "
        "ingested_at FROM documents WHERE id = %s",
        (document_id,),
    ).fetchone()
    if not doc:
        raise HTTPException(404, f"ez da {document_id} dokumentua aurkitu")
    if page is not None:
        row = conn.execute(
            "SELECT content FROM document_pages WHERE document_id = %s AND page_no = %s",
            (document_id, page),
        ).fetchone()
        if not row:
            raise HTTPException(404, f"el documento {document_id} no tiene pagina {page}")
        doc["page"] = {"page_no": page, "content": row["content"]}
    return doc


@app.get("/documents/{document_id}/original")
def original(document_id: int, conn: psycopg.Connection = Depends(get_conn)):
    """Sirve el fichero original, si sigue estando donde se ingirio."""
    row = conn.execute(
        "SELECT source_path, title FROM documents WHERE id = %s", (document_id,)
    ).fetchone()
    if not row:
        raise HTTPException(404, f"ez da {document_id} dokumentua aurkitu")
    path = config.ruta_real(row["source_path"])
    if not path.is_file():
        raise HTTPException(
            410, f"jatorrizkoa jada ez dago hemen: {config.ruta_visible(row['source_path'])}"
        )
    return FileResponse(path, filename=path.name)


# FASE 4: el build del frontend se monta aqui si existe.
if STATIC_DIR.is_dir():
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
