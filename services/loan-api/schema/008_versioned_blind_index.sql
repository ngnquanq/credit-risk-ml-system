-- ADR-0014 amendment: the citizen-id blind index carries the HMAC key version ('h2:<64 hex>', 67 characters).
-- Existing values are bare 64-character hex (the unversioned legacy key h1) and stay valid. Widening only;
-- no row is rewritten by value (a type change from CHAR to VARCHAR keeps the stored 64 characters).
-- Apply before APP_PII_HMAC_KEY lists a new first key.
DO $$
BEGIN
    IF (SELECT character_maximum_length FROM information_schema.columns
        WHERE table_name = 'applicant_identity' AND column_name = 'citizen_id_hmac') < 80 THEN
        ALTER TABLE applicant_identity ALTER COLUMN citizen_id_hmac TYPE VARCHAR(80);
    END IF;
END $$;
