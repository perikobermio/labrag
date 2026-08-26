-- FASE 6: columna de vectores.
-- El INDICE NO se crea aqui: construir HNSW sobre una columna vacia y luego
-- insertar 2.500 filas es bastante mas lento que rellenar primero e indexar
-- despues. Lo crea `python -m labrag.embed` al terminar el relleno.
--
-- La dimension debe coincidir con el modelo (EMBED_DIM). Cambiar de modelo con
-- otra dimension obliga a recrear la columna y re-embeddar todo: por eso queda
-- anotado en documents.meta con que modelo se indexo cada cosa.

ALTER TABLE chunks ADD COLUMN IF NOT EXISTS embedding vector(384);

-- Con que modelo se genero cada vector. Si se cambia de modelo, esta columna
-- dice que filas estan obsoletas sin tener que adivinarlo.
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS embed_model text;

CREATE INDEX IF NOT EXISTS chunks_sin_vector
  ON chunks (id) WHERE embedding IS NULL;
