-- Cache de respuestas de la LLM.
--
-- Motivo concreto: la URL lleva la pregunta (?q=) para que un resultado sea
-- enlazable, asi que un F5 relanzaba la consulta y gastaba cuota del plan
-- gratuito (8.000 tokens/min en Groq). Con esto, recargar o compartir un
-- enlace es gratis e instantaneo.
--
-- En tabla y no en memoria a proposito: sobrevive a los reinicios de la API y
-- la comparten todos los procesos, que en un NAS con poca RAM importa.

CREATE TABLE IF NOT EXISTS answer_cache (
  clave       text PRIMARY KEY,     -- hash de pregunta + parametros + corpus
  pregunta    text        NOT NULL,
  respuesta   jsonb       NOT NULL, -- el payload completo de /ask
  modelo      text        NOT NULL,
  usos        int         NOT NULL DEFAULT 1,
  created_at  timestamptz NOT NULL DEFAULT now(),
  used_at     timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS answer_cache_used ON answer_cache (used_at);
