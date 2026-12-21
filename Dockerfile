# ---------------------------------------------------------------------------
# Etapa 1: frontend. src/labrag/static/ esta en .gitignore, asi que en el NAS
# no existe tras un git pull: se construye aqui y la imagen sale completa.
# Node 18 porque Vite 5 es lo que usa el proyecto (Vite 7 exigiria Node 20).
# ---------------------------------------------------------------------------
FROM node:18-alpine AS frontend

WORKDIR /frontend
# Misma interceptacion TLS que en la etapa de Python: sin esta CA, `npm ci`
# no puede hablar con el registro y revienta ("Exit handler never called").
# Node lee NODE_EXTRA_CA_CERTS y la suma a su almacen de confianza.
COPY docker/corp-ca.crt /usr/local/share/ca-certificates/corp-ca.crt
ENV NODE_EXTRA_CA_CERTS=/usr/local/share/ca-certificates/corp-ca.crt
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

# Certificado raiz corporativo: la red intercepta el trafico TLS, asi que sin
# esta CA el `pip install` de mas abajo falla con CERTIFICATE_VERIFY_FAILED. Se
# copia al almacen del sistema y update-ca-certificates lo integra en el bundle
# que usan pip/requests. El .crt vive en el contexto de build, no en el repo.
COPY docker/corp-ca.crt /usr/local/share/ca-certificates/corp-ca.crt

# ocrmypdf + tesseract con spa/eus: sin los datos de idioma el OCR de PDFs
# escaneados no funciona (ver src/labrag/ocr.py). ghostscript y pngquant los
# usa ocrmypdf para reescribir el PDF. ca-certificates aporta
# update-ca-certificates para registrar la CA corporativa copiada arriba.
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates \
      ocrmypdf \
      tesseract-ocr \
      tesseract-ocr-spa \
      tesseract-ocr-eus \
      ghostscript \
      pngquant \
 && update-ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# pip y las librerias que hablan HTTPS (requests, httpx, fastembed) usan este
# bundle, que ya incluye la CA corporativa tras update-ca-certificates.
ENV PIP_CERT=/etc/ssl/certs/ca-certificates.crt \
    REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt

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
