-- Fecha del propio documento (la del acta, la de firma del convenio...), que
-- no es la de incorporacion: esa es `ingested_at`. Se rellena con la que
-- indique quien lo incorpora o, al escanear, con la de los metadatos del
-- fichero (o su fecha de modificacion si no los trae).
ALTER TABLE documents ADD COLUMN IF NOT EXISTS document_date date;
CREATE INDEX IF NOT EXISTS documents_document_date_idx ON documents (document_date);
