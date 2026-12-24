-- La fecha del documento ya no sale de los metadatos del PDF/DOCX ni de la
-- fecha de modificacion en disco: son la fecha del FICHERO (creacion o
-- subida), no la del documento, y las respuestas priorizan lo mas reciente.
-- Las que se sacaron asi se vacian; se puede poner la buena desde el arbol.
UPDATE documents
   SET document_date = NULL,
       meta = meta - 'date_source'
 WHERE meta->>'date_source' IN ('metadatos', 'fichero');
