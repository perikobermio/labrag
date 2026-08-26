-- FASE 2: fragmentos. La columna `embedding` NO se crea aqui: llega en la
-- FASE 6, cuando ya se sepa que modelo (y que dimension) se usa.

CREATE TABLE IF NOT EXISTS chunks (
  id           bigserial PRIMARY KEY,
  document_id  bigint  NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  ord          int     NOT NULL,          -- orden dentro del documento
  content      text    NOT NULL,
  heading_path text,                      -- "Titulo III > Articulo 34"
  page_from    int,
  page_to      int,
  token_count  int     NOT NULL,
  char_count   int     NOT NULL,
  -- El heading entra en el indice lexico: asi "articulo 34" encuentra su
  -- fragmento aunque el numero no se repita en el cuerpo del texto.
  tsv tsvector GENERATED ALWAYS AS (
    to_tsvector('spanish', coalesce(heading_path, '') || ' ' || content)
  ) STORED,
  UNIQUE (document_id, ord)
);

CREATE INDEX IF NOT EXISTS chunks_tsv_gin ON chunks USING gin (tsv);
CREATE INDEX IF NOT EXISTS chunks_document_idx ON chunks (document_id);
-- Red de seguridad para erratas y busqueda parcial (FASE 3).
CREATE INDEX IF NOT EXISTS chunks_content_trgm
  ON chunks USING gin (content gin_trgm_ops);
