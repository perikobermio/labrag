#!/bin/sh
# Migrar y luego servir, en ese orden y en el mismo sitio: la API no migra
# sola (un cambio de esquema silencioso al arrancar es mala idea), pero
# olvidarse de migrar da errores desconcertantes. Es el mismo criterio que el
# target `serve` del Makefile.
set -e

echo "[entrypoint] esperando a Postgres..."
python - <<'PY'
import sys, time
sys.path.insert(0, "/app/src")
from labrag import db

for intento in range(60):
    try:
        with db.connect() as conn:
            conn.execute("SELECT 1")
        break
    except Exception as exc:
        if intento == 59:
            print(f"[entrypoint] Postgres no responde: {exc}")
            raise
        time.sleep(1)
PY

echo "[entrypoint] migrando..."
python -c "from labrag import db; print('[entrypoint]', db.migrate() or 'sin migraciones pendientes')"

echo "[entrypoint] arrancando uvicorn en ${API_HOST}:${API_PORT}"
# Sin --reload: esto es produccion, no desarrollo.
exec uvicorn labrag.api:app --host "${API_HOST}" --port "${API_PORT}"
