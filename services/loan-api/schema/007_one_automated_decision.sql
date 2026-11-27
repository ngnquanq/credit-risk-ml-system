-- One automated decision per application. The decision recorder sets automated_decision = true on
-- the rows it writes from the scoring, timeout and scoring-dead-letter topics; the partial unique
-- index lets only the first one in. Existing rows stay NULL (nothing is rewritten or deleted).
-- Human review rows are written with NULL and are not limited.
ALTER TABLE application_status_log ADD COLUMN IF NOT EXISTS automated_decision BOOLEAN;
CREATE UNIQUE INDEX IF NOT EXISTS uq_status_log_one_automated_decision
    ON application_status_log(sk_id_curr) WHERE automated_decision;
