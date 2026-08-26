.PHONY: up down logs migrate ingest chunk sample embed embed-all serve serve-lan front-install front-build front-dev bench llm-check eval test psql clean

up:            ## arranca Postgres+pgvector
	docker compose up -d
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
