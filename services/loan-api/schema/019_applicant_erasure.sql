-- ADR-0027: right to erasure by crypto-shredding. An erased applicant keeps the identity row as a tombstone
-- (opaque customer_ref, when, by whom) so decisions, scores, reason codes and audit rows stay keyed and reportable;
-- every personal field, the wrapped data keys inside the tokens and the blind index are removed.
BEGIN;
ALTER TABLE applicant_identity ALTER COLUMN citizen_id_hmac DROP NOT NULL;
ALTER TABLE applicant_identity ALTER COLUMN full_name_enc DROP NOT NULL;
ALTER TABLE applicant_identity ALTER COLUMN citizen_id_enc DROP NOT NULL;
ALTER TABLE applicant_identity ALTER COLUMN phone_enc DROP NOT NULL;
ALTER TABLE applicant_identity ALTER COLUMN citizen_id_last3 DROP NOT NULL;
ALTER TABLE applicant_identity ALTER COLUMN phone_last3 DROP NOT NULL;
ALTER TABLE applicant_identity ALTER COLUMN key_id DROP NOT NULL;
ALTER TABLE applicant_identity ADD COLUMN IF NOT EXISTS erased_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE applicant_identity ADD COLUMN IF NOT EXISTS erased_by VARCHAR(64);

-- A live row has every personal field; an erased row has none of them.
ALTER TABLE applicant_identity DROP CONSTRAINT IF EXISTS ck_applicant_identity_erasure;
ALTER TABLE applicant_identity ADD CONSTRAINT ck_applicant_identity_erasure CHECK (
    (erased_at IS NULL AND citizen_id_hmac IS NOT NULL AND full_name_enc IS NOT NULL AND citizen_id_enc IS NOT NULL
        AND phone_enc IS NOT NULL AND citizen_id_last3 IS NOT NULL AND phone_last3 IS NOT NULL AND key_id IS NOT NULL)
    OR
    (erased_at IS NOT NULL AND citizen_id_hmac IS NULL AND full_name_enc IS NULL AND citizen_id_enc IS NULL
        AND phone_enc IS NULL AND citizen_id_last3 IS NULL AND phone_last3 IS NULL AND key_id IS NULL)
);
COMMIT;
