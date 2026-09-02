# ---------------------------------------------------------------------------
# Etapa 1: frontend. src/labrag/static/ esta en .gitignore, asi que en el NAS
# no existe tras un git pull: se construye aqui y la imagen sale completa.
# Node 18 porque Vite 5 es lo que usa el proyecto (Vite 7 exigiria Node 20).
# ---------------------------------------------------------------------------
FROM node:18-alpine AS frontend

WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
# vite.config.js manda el build a ../src/labrag/static; desde /frontend eso
# cae en /src/labrag/static.
RUN npm run build

# ---------------------------------------------------------------------------
# Etapa 2: la API. Sirve tambien el frontend construido desde
# src/labrag/static/, asi que en el NAS no hace falta nginx delante.
# ---------------------------------------------------------------------------
FROM python:3.12-slim

# ocrmypdf + tesseract con spa/eus: sin los datos de idioma el OCR de PDFs
# escaneados no funciona (ver src/labrag/ocr.py). ghostscript y pngquant los
# usa ocrmypdf para reescribir el PDF.
RUN apt-get update && apt-get install -y --no-install-recommends \
      ocrmypdf \
      tesseract-ocr \
      tesseract-ocr-spa \
      tesseract-ocr-eus \
      ghostscript \
      pngquant \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Las dependencias en su propia capa: cambiar codigo no reinstala todo.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# config.ROOT son parents[2] de src/labrag/config.py, o sea /app: las rutas
# relativas (sql/, data/raw) se resuelven aqui igual que fuera del contenedor.
COPY sql/ ./sql/
COPY src/ ./src/
COPY --from=frontend /src/labrag/static/ ./src/labrag/static/
COPY docker/entrypoint.sh /entrypoint.sh

ENV PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1 \
    API_HOST=0.0.0.0 \
    API_PORT=8002 \
    FASTEMBED_CACHE_PATH=/app/.cache/fastembed

# El modelo de embeddings se descarga la primera vez; el volumen que compose
# monta en esta ruta evita repetirlo en cada recreacion del contenedor.
RUN mkdir -p /app/.cache/fastembed

EXPOSE 8002
ENTRYPOINT ["/entrypoint.sh"]
