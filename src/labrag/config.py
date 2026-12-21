"""Configuracion. Se lee del entorno, con .env como respaldo.

El .env NO sobreescribe variables ya presentes en el entorno: lo que se pasa
por linea de comandos o por docker compose siempre manda.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env", override=False)


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


# --- base de datos ---------------------------------------------------------
DATABASE_URL = _env(
    "DATABASE_URL", "postgresql://labrag:labrag@localhost:5433/labrag"
)
SQL_DIR = ROOT / "sql"

# --- documentacion consultable --------------------------------------------
# Carpeta donde viven los documentos que se pueden consultar. Es donde aterriza
# lo que se sube desde la web y lo que lee `make ingest`.
def _path(value: str) -> Path:
    """Las rutas relativas se resuelven contra la raiz del proyecto, no contra
    el directorio de trabajo: asi `make ingest` y la API coinciden."""
    p = Path(value).expanduser()
    return p if p.is_absolute() else (ROOT / p).resolve()


DOCS_PATH = _path(_env("DOCS_PATH", "data/raw"))

# La MISMA carpeta vista desde fuera del contenedor. Con Compose, DOCS_PATH vale
# /app/docs, que no le dice nada a quien usa la web: esta es la que se muestra.
# Solo informativa; sin contenedor coincide con DOCS_PATH.
def docs_path_display() -> str:
    """Funcion y no constante: sigue a DOCS_PATH si se cambia en caliente."""
    if Path("/.dockerenv").exists() and (host := _env("DOCS_HOST_PATH", "")):
        return host
    return str(DOCS_PATH)


# --- rutas de los documentos ------------------------------------------------
# En la base de datos se guarda la ruta RELATIVA a DOCS_PATH (Aktak/x.pdf), no
# la absoluta. La misma carpeta se ve como /app/docs desde el contenedor y como
# /home/... desde el host: con rutas absolutas, indexar desde la terminal y
# desde la web se "reubicaban" mutuamente todos los documentos en cada escaneo.
# Un fichero fuera de DOCS_PATH (ingerido a mano desde otro sitio) se guarda
# con su ruta absoluta, como antes; y las filas antiguas absolutas siguen
# funcionando.
def ruta_guardada(path: Path) -> str:
    """Lo que se guarda en documents.source_path."""
    try:
        return Path(path).resolve().relative_to(DOCS_PATH.resolve()).as_posix()
    except (ValueError, OSError):
        return str(path)


def ruta_real(guardada: str) -> Path:
    """Donde esta el fichero para ESTE proceso (host o contenedor)."""
    p = Path(guardada)
    return p if p.is_absolute() else DOCS_PATH / p


def ruta_visible(guardada: str) -> str:
    """La ruta que reconoce una persona: la del host, tambien en Docker."""
    p = Path(guardada)
    return str(p if p.is_absolute() else Path(docs_path_display()) / p)

# Opcional: si los originales se publican en otra URL (una intranet, un
# recurso compartido del NAS), las citas apuntaran ahi en lugar de al endpoint
# /documents/{id}/original de esta API. Se espera la raiz que corresponde a
# DOCS_PATH, sin barra final.
DOCS_BASE_URL = _env("DOCS_BASE_URL", "").rstrip("/") or None

# Como se enlaza un documento desde la interfaz:
#   file -> su ruta natural en disco (file://). Es la ruta de verdad, y se
#           puede copiar, pero OJO: los navegadores BLOQUEAN abrir file:// desde
#           una pagina http ("Not allowed to load local resource"), asi que
#           pulsar no abre nada; la interfaz copia la ruta al portapapeles.
#   api  -> se sirve el fichero por /documents/{id}/original. Menos "natural",
#           pero se abre de un clic y funciona desde otra maquina.
# Si DOCS_BASE_URL esta definido, manda sobre las dos: es una URL de verdad.
DOCS_LINK_MODE = _env("DOCS_LINK_MODE", "file").strip().lower()

# Tamano maximo por fichero subido.
MAX_UPLOAD_MB = int(_env("MAX_UPLOAD_MB", "100"))

# Recuperador por defecto: lexical | vector | hybrid. Con ?retriever= se puede
# forzar otro por consulta, que es como se comparan sobre las mismas preguntas.
RETRIEVER = _env("RETRIEVER", "hybrid").strip().lower()

# --- API ------------------------------------------------------------------
API_HOST = _env("API_HOST", "127.0.0.1")
API_PORT = int(_env("API_PORT", "8002"))

# --- OCR de PDFs escaneados ------------------------------------------------
OCR_ENABLED = _env("OCR_ENABLED", "true").lower() in ("1", "true", "yes")
# Idiomas para tesseract, separados por "+". El orden importa poco; incluir
# demasiados solo ralentiza.
OCR_LANGS = _env("OCR_LANGS", "spa+eus")
# Carpeta con los .traineddata. Vacio = los del sistema. Se usa una propia
# cuando el sistema no trae los idiomas y no se puede instalar como root.
TESSDATA_PREFIX = Path(_env("TESSDATA_PREFIX", "")) if _env("TESSDATA_PREFIX", "") else None
# El OCR es lento: minutos en un documento de decenas de paginas.
OCR_TIMEOUT = float(_env("OCR_TIMEOUT", "1800"))
OCR_ROTATE = _env("OCR_ROTATE", "true").lower() in ("1", "true", "yes")
OCR_DESKEW = _env("OCR_DESKEW", "true").lower() in ("1", "true", "yes")

# --- FASE 6: embeddings ---------------------------------------------------
# Local por defecto: un modelo de embeddings pequenio cabe en un N100, no tiene
# limite de peticiones y no manda cada consulta a un tercero.
EMBED_PROVIDER = _env("EMBED_PROVIDER", "fastembed").strip().lower()
EMBED_MODEL = _env(
    "EMBED_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
)
# Debe coincidir con el modelo Y con la columna vector(N) de la base de datos.
EMBED_DIM = int(_env("EMBED_DIM", "384"))
EMBED_BATCH = int(_env("EMBED_BATCH", "32"))

# Peso de cada pasada en la busqueda hibrida (RRF). Por defecto, iguales: el
# set de evaluacion de la FASE 5 es lo que debe decidir si conviene desnivelar.
HYBRID_WEIGHT_LEXICAL = float(_env("HYBRID_WEIGHT_LEXICAL", "1.0"))
HYBRID_WEIGHT_VECTOR = float(_env("HYBRID_WEIGHT_VECTOR", "1.0"))
# Plazas reservadas: cuantos de los primeros puestos de CADA pasada entran
# siempre en el resultado, pase lo que pase con la fusion. Sin esto, un
# fragmento que una pasada pone primera puede caerse del top-k porque los
# fragmentos vistos por las dos copan los primeros puestos.
HYBRID_RESERVE = int(_env("HYBRID_RESERVE", "0"))

# ef_search de HNSW: mas alto = mejor recall y mas lento. 60 es un punto
# razonable para un corpus de unos miles de fragmentos.
HNSW_EF_SEARCH = int(_env("HNSW_EF_SEARCH", "60"))

# --- FASE 7: generacion ---------------------------------------------------
# Cambiar de proveedor es cambiar esta linea. "none" deja la app en modo
# busqueda: /ask responde 503 y el frontend sigue funcionando sin redaccion.
# Admite una cadena: "groq,gemini,ollama". Si el primero falla (cuota, caida,
# red) contesta el siguiente. El primero es el proveedor "principal".
LLM_PROVIDERS = [
    p.strip().lower()
    for p in _env("LLM_PROVIDER", "none").split(",")
    if p.strip()
] or ["none"]
LLM_PROVIDER = LLM_PROVIDERS[0]

# Proveedores que hablan el dialecto de OpenAI. Basta la URL y una clave, asi
# que anadir uno nuevo es anadir una fila aqui — o poner LLM_BASE_URL a mano.
OPENAI_COMPATIBLE = {
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        # Groq usa identificadores concretos y su catalogo cambia: si da un 404,
        # `make llm-check` lista los que admite tu clave.
        "model": "openai/gpt-oss-120b",
        "key_env": "GROQ_API_KEY",
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        # Los modelos ":free" van y vienen y estan compartidos (dan 429 con
        # facilidad): `make llm-check` lista los que admite tu clave hoy.
        "model": "nvidia/nemotron-3-super-120b-a12b:free",
        "key_env": "OPENROUTER_API_KEY",
    },
    "cerebras": {
        "base_url": "https://api.cerebras.ai/v1",
        # Mismo modelo que sirve Groq: como relevo, responde con el mismo
        # estilo y calidad que el principal.
        "model": "gpt-oss-120b",
        "key_env": "CEREBRAS_API_KEY",
    },
    "gemini": {
        # Google publica un endpoint compatible con OpenAI.
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        # Alias, no version fija: los identificadores con numero desaparecen del
        # catalogo (gemini-2.0-flash ya no existe) y el alias sobrevive. El
        # precio es que el modelo puede cambiar por debajo.
        "model": "gemini-flash-latest",
        "key_env": "GEMINI_API_KEY",
    },
    "mistral": {
        "base_url": "https://api.mistral.ai/v1",
        # medium y no small: con los MISMOS fragmentos, small contestaba "no lo
        # encuentro" donde medium daba la cifra correcta. Es el problema de
        # disciplina de los modelos pequenios, medido aqui tambien.
        "model": "mistral-medium-latest",
        "key_env": "MISTRAL_API_KEY",
    },
    "opencode": {
        # OpenCode Go (suscripcion). La URL es /inference/go, no /zen/v1: esa es
        # la de pago por uso, que cobra del saldo y no de la suscripcion. Go
        # exige ademas una sesion estable por conversacion (x-opencode-session)
        # y un user-agent propio: ver OpenAICompatibleGenerator._headers.
        "base_url": "https://opencode.ai/inference/go/v1",
        # Rapido (~2 s) y bueno en castellano. El catalogo de Go cambia:
        # `make llm-check` lista los que admite tu clave.
        "model": "deepseek-v4.1-flash",
        "key_env": "OPENCODE_API_KEY",
    },
    # Cualquier otro: se configura LLM_BASE_URL y LLM_API_KEY a mano.
    "openai_compatible": {"base_url": "", "model": "", "key_env": "LLM_API_KEY"},
}

_PRESET = OPENAI_COMPATIBLE.get(LLM_PROVIDER, {})

# Modelo por proveedor. Si LLM_MODEL esta vacio se usa el de esta tabla.
LLM_DEFAULT_MODELS = {"anthropic": "claude-opus-5", "ollama": "qwen3:4b"}
LLM_MODEL = (
    _env("LLM_MODEL", "")
    or LLM_DEFAULT_MODELS.get(LLM_PROVIDER, "")
    or _PRESET.get("model", "")
)

# URL y clave del proveedor compatible con OpenAI. LLM_BASE_URL manda sobre el
# preset, para poder apuntar a cualquier servicio sin tocar codigo.
LLM_BASE_URL = _env("LLM_BASE_URL", "").rstrip("/") or _PRESET.get("base_url", "")
# La clave se busca primero en la variable propia del proveedor (GROQ_API_KEY,
# GEMINI_API_KEY...) y si no, en LLM_API_KEY.
LLM_API_KEY = _env(_PRESET.get("key_env", "LLM_API_KEY"), "") or _env("LLM_API_KEY", "")

# Cortesia con proveedores que lo piden (OpenRouter lo usa para atribucion).
LLM_APP_URL = _env("LLM_APP_URL", "https://github.com/local/labrag")

LLM_MAX_TOKENS = int(_env("LLM_MAX_TOKENS", "2000"))

# Espera maxima por el PRIMER token de un proveedor remoto (y por cada trozo
# despues). Medido: Gemini tarda 13-17 s desde esta red y a veces no contesta,
# asi que sin tope una cadena se queda colgada del eslabon lento en vez de
# pasar al siguiente. No se aplica a Ollama, que en CPU tarda legitimamente
# mucho mas y tiene su propio tiempo.
LLM_READ_TIMEOUT = float(_env("LLM_READ_TIMEOUT", "45"))

# Turnos anteriores que se le recuerdan al modelo. Se envian solo la pregunta y
# la respuesta, no los fragmentos: repetirlos multiplicaria el prompt.
HISTORY_TURNS = int(_env("HISTORY_TURNS", "10"))
# Tope de tokens del historial. Importa por el limite por minuto del proveedor:
# el historial compite con los fragmentos por el mismo presupuesto.
HISTORY_MAX_TOKENS = int(_env("HISTORY_MAX_TOKENS", "1200"))
# Cuantos fragmentos se le pasan al modelo. Mas contexto no es mejor: cuesta
# mas y diluye la atencion sobre el fragmento que de verdad responde.
LLM_TOP_K = int(_env("LLM_TOP_K", "5"))

# Solo Anthropic. Esfuerzo de razonamiento: "low" sobra para redactar sobre
# fragmentos ya recuperados.
LLM_EFFORT = _env("LLM_EFFORT", "low")

# --- resolucion por proveedor ---------------------------------------------
# Regla unica para las tres piezas (modelo, URL y clave): las variables
# GLOBALES (LLM_MODEL, LLM_BASE_URL, LLM_API_KEY) solo se aplican cuando hay UN
# proveedor configurado. Con una cadena serian una trampa: al reordenarla, los
# valores del primero se le aplicarian al nuevo primero. Un fallo real que costo
# encontrar: Gemini recibia el modelo y la URL de Groq y respondia 401.


def _unico() -> bool:
    return len(LLM_PROVIDERS) == 1


def modelo_de(proveedor: str) -> str:
    """Modelo de un proveedor concreto de la cadena."""
    if especifico := _env(f"LLM_MODEL_{proveedor.upper().replace('-', '_')}", ""):
        return especifico
    # Se lee del modulo y no del entorno para que sobreescribir la
    # configuracion en caliente tenga efecto (y para que los tests existan).
    if _unico() and proveedor == LLM_PROVIDER and LLM_MODEL:
        return LLM_MODEL
    return LLM_DEFAULT_MODELS.get(proveedor) or OPENAI_COMPATIBLE.get(
        proveedor, {}
    ).get("model", "")


def base_url_de(proveedor: str) -> str:
    """URL del proveedor: la suya, no la del principal."""
    del_preset = OPENAI_COMPATIBLE.get(proveedor, {}).get("base_url", "")
    if _unico() and LLM_BASE_URL:
        return LLM_BASE_URL.rstrip("/")
    # `openai_compatible` no tiene URL propia: es el hueco para un proveedor no
    # listado, y ahi LLM_BASE_URL es la unica fuente posible.
    return (del_preset or LLM_BASE_URL).rstrip("/")


def clave_de(proveedor: str) -> str:
    """Clave del proveedor, de SU variable de entorno."""
    propia = OPENAI_COMPATIBLE.get(proveedor, {}).get("key_env", "")
    if propia and (valor := _env(propia, "")):
        return valor
    if _unico() and LLM_API_KEY:
        return LLM_API_KEY
    return ""


# Solo Ollama (el LLM local del NAS).
OLLAMA_URL = _env("OLLAMA_URL", "http://localhost:11434").rstrip("/")

# Ventana de contexto. Ollama usa 4096 por defecto y TRUNCA EN SILENCIO lo que
# sobra: con 5 fragmentos de hasta 800 tokens mas el prompt de sistema nos
# pasamos, y el modelo dejaria de ver los ultimos fragmentos sin avisar.
OLLAMA_NUM_CTX = int(_env("OLLAMA_NUM_CTX", "8192"))

# Cuanto tiempo mantiene Ollama el modelo en memoria. En un NAS con disco lento
# recargarlo en cada consulta se nota mucho.
OLLAMA_KEEP_ALIVE = _env("OLLAMA_KEEP_ALIVE", "30m")

# Modelos como qwen3 razonan por defecto y emiten bloques <think>. En CPU eso
# es gastar los tokens mas caros en algo que aqui no aporta: los fragmentos ya
# estan seleccionados. Se desactiva salvo que se pida lo contrario.
OLLAMA_THINK = _env("OLLAMA_THINK", "false").lower() in ("1", "true", "yes")
