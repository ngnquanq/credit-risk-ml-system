-- Reduced demo schema: migrations 001 to 006 of services/loan-api/schema only, applied in order. The cluster applies all of
-- them (up to 021 at the time of writing); the API creates missing ORM tables on startup, which does not apply the later SQL
-- migrations or their indexes. A working local demo therefore says nothing about migrations 007 and later: test those
-- against a disposable PostgreSQL (tests/integration) or the lab upgrade sequence in docs/03-handoff/test-env-runbook.md.
\i /schemas/001_create_loan_applications.sql
\i /schemas/002_create_application_status_log.sql
\i /schemas/003_status_log_event_id.sql
\i /schemas/004_ownership_and_policy.sql
\i /schemas/005_case_note.sql
\i /schemas/006_public_ids_and_identity.sql
