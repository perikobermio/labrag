-- FASE 6: texto que se vectoriza, separado del que se muestra.
--
-- El convenio es bilingue y el PDF entrega castellano y euskera intercalados.
-- Vectorizar la mezcla degrada el embedding de forma medible (0,454 frente a
-- 0,606 de similitud en el caso que motivo el cambio), asi que se guarda
-- aparte el texto filtrado.
--
-- `content` no se toca: es lo que se muestra y lo que se cita.
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS content_embed text;
