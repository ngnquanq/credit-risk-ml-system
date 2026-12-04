-- Idempotency keys for POST /api/v1/applications (24-hour replay window).
-- Scoped per authenticated caller (actor_sub) so keys cannot probe another caller's submissions.
CREATE TABLE IF NOT EXISTS application_idempotency (
    actor_sub       VARCHAR(64) NOT NULL,
    idempotency_key VARCHAR(128) NOT NULL,
    request_hash    CHAR(64) NOT NULL,
    public_id       UUID NOT NULL,
    status          VARCHAR(50) NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at      TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (actor_sub, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_application_idempotency_expires_at
    ON application_idempotency (expires_at);
