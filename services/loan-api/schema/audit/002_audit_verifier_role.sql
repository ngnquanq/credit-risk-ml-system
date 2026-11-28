-- E13: the daily audit-verify CronJob re-reads every row (hashes included) but never writes.
-- It gets its own login role instead of reusing audit_writer (INSERT) or audit_reader (view without hashes).
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'audit_verifier') THEN
        CREATE ROLE audit_verifier LOGIN;
    END IF;
END $$;

GRANT SELECT ON audit_event TO audit_verifier;
