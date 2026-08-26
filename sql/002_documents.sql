-- FASE 1: documentos y su texto extraido pagina a pagina.
-- El texto por pagina es lo que alimenta al chunker de la FASE 2 y lo que
-- permite citar "pagina N" en la FASE 8.

CREATE TABLE IF NOT EXISTS documents (
  id           bigserial PRIMARY KEY,
  source_path  text        NOT NULL,
  title        text        NOT NULL,
  doc_type     text,
  sha256       char(64)    NOT NULL UNIQUE,
  page_count   int         NOT NULL DEFAULT 0,
  char_count   int         NOT NULL DEFAULT 0,
  meta         jsonb       NOT NULL DEFAULT '{}',
  ingested_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS documents_doc_type_idx ON documents (doc_type);

CREATE TABLE IF NOT EXISTS document_pages (
  document_id bigint NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  page_no     int    NOT NULL,
  content     text   NOT NULL,
  PRIMARY KEY (document_id, page_no)
);
