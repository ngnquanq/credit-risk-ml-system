-- Exclusive, renewable manual-review claims (15 minute maximum window).
CREATE TABLE IF NOT EXISTS review_lease (
    sk_id_curr VARCHAR(255) PRIMARY KEY REFERENCES loan_applications(sk_id_curr) ON DELETE CASCADE,
    reviewer_sub VARCHAR(64) NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_review_lease_expiry ON review_lease(expires_at);
