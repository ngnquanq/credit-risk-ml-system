CREATE TABLE IF NOT EXISTS retraining_audit_event (
    event_id text PRIMARY KEY CHECK (event_id ~ '^[0-9a-f]{64}$'),
    occurred_at timestamptz NOT NULL,
    event_type text NOT NULL,
    model_version text NOT NULL,
    evidence_revision text NOT NULL CHECK (evidence_revision ~ '^[0-9a-f]{64}$'),
    details jsonb NOT NULL
);

CREATE INDEX IF NOT EXISTS retraining_audit_event_revision_idx
    ON retraining_audit_event (evidence_revision, occurred_at);
