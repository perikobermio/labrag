.PHONY: up down logs migrate ingest chunk sample embed embed-all serve serve-lan front-install front-build front-dev bench llm-check eval test psql clean prod-build prod-up prod-down prod-logs prod-restart prod-ps prod-ingest prod-chunk prod-embed prod-shell prod-backup

# Desarrollo: solo la base de datos. La API se levanta a mano con `make serve`
# para tener recarga en caliente.
up:            ## arranca Postgres+pgvector
	docker compose up -d db
	docker compose exec -T db sh -c 'until pg_isready -U $${POSTGRES_USER} -q; do sleep 1; done'

down:
	docker compose down

logs:
	docker compose logs -f db

migrate:
	PYTHONPATH=src .venv/bin/python -c "from labrag import db; print(db.migrate() or 'sin migraciones pendientes')"

ingest:
	PYTHONPATH=src .venv/bin/python -m labrag.ingest.pipeline data/raw

test:
	PYTHONPATH=src .venv/bin/python -m pytest -q

psql:
	docker compose exec db psql -U labrag -d labrag

clean:
	docker compose down -v

chunk:
	PYTHONPATH=src .venv/bin/python -m labrag.ingest.chunk_store --all

sample:
	PYTHONPATH=src .venv/bin/python -m labrag.ingest.chunk_store --sample 20

API_PORT ?= 8002
API_HOST ?= 127.0.0.1

# Depende de migrate: la API no migra sola (un cambio de esquema silencioso al
# arrancar es mala idea), pero olvidarse de migrar da errores desconcertantes.
serve: migrate
	PYTHONPATH=src .venv/bin/uvicorn labrag.api:app --reload \
	  --host $(API_HOST) --port $(API_PORT)

serve-lan: migrate
	PYTHONPATH=src .venv/bin/uvicorn labrag.api:app --host 0.0.0.0 --port $(API_PORT)

front-install:
	cd frontend && npm install

front-build:
	cd frontend && npm run build

front-dev:
	cd frontend && npm run dev

bench:
	PYTHONPATH=src .venv/bin/python eval/bench_llm.py --muestra

llm-check:
	PYTHONPATH=src .venv/bin/python -m labrag.generation.check --modelos

embed:
	PYTHONPATH=src .venv/bin/python -m labrag.embed

embed-all:
	PYTHONPATH=src .venv/bin/python -m labrag.embed --all

eval:
	PYTHONPATH=src .venv/bin/python eval/run_eval.py --detalle

# --- produccion (NAS) ------------------------------------------------------
# Aqui la API NO se levanta a mano: es un servicio de compose con
# restart: unless-stopped, asi que vuelve sola tras reiniciar la maquina.
# El entrypoint migra antes de servir, igual que hace el target `serve`.

prod-build:    ## construye la imagen de la API (incluye el build del frontend)
	docker compose build api

prod-up: prod-build  ## levanta produccion: db + api (mismos modelos que dev)
	docker compose up -d
	@echo "API en http://$$(hostname -I | awk '{print $$1}'):$${API_PORT:-8002}"

prod-down:
	docker compose down

prod-restart:
	docker compose restart api

prod-logs:
	docker compose logs -f api

prod-ps:
	docker compose ps

# Las tareas de CLI se ejecutan DENTRO del contenedor: en el NAS no hace falta
# venv ni requirements, solo Docker. Ojo, son `exec`, asi que el contenedor
# tiene que estar levantado.

prod-ingest:   ## ingiere lo que haya en la carpeta de documentos (DOCS_HOST_PATH)
	docker compose exec api python -m labrag.ingest.pipeline

prod-chunk:    ## retrocea todo (tras tocar TARGET_TOKENS, OVERLAP_RATIO...)
	docker compose exec api python -m labrag.ingest.chunk_store --all

prod-embed:    ## embedda los fragmentos pendientes
	docker compose exec api python -m labrag.embed

prod-shell:
	docker compose exec api bash

prod-backup:   ## pg_dump a data/backups con la fecha en el nombre
	@mkdir -p data/backups
	docker compose exec -T db pg_dump -U $${POSTGRES_USER:-labrag} $${POSTGRES_DB:-labrag} \
	  | gzip > data/backups/labrag-$$(date +%Y%m%d-%H%M).sql.gz
	@ls -lh data/backups | tail -1
