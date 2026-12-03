"""Migration 019 (applicant erasure tombstone): contract and wiring."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
V019 = (ROOT / "services/loan-api/schema/019_applicant_erasure.sql").read_text(encoding="utf-8")


def test_019_makes_personal_fields_nullable_and_adds_the_marker():
    for col in ("citizen_id_hmac", "full_name_enc", "citizen_id_enc", "phone_enc", "citizen_id_last3",
                "phone_last3", "key_id"):
        assert f"ALTER COLUMN {col} DROP NOT NULL" in V019
    assert "ADD COLUMN IF NOT EXISTS erased_at" in V019 and "ADD COLUMN IF NOT EXISTS erased_by" in V019
    assert "ck_applicant_identity_erasure" in V019  # an erased row has no personal field, a live row has all of them
    assert V019.strip().startswith("--") and "BEGIN;" in V019 and V019.rstrip().endswith("COMMIT;")


def test_019_is_in_the_init_configmap_and_the_apply_script():
    cm = yaml.safe_load((ROOT / "platform/storage/operational-db/03-db-init.yaml").read_text(encoding="utf-8"))["data"]
    assert "\\i /schemas/019_applicant_erasure.sql" in cm["init-ops-database.sql"]
    assert cm["019_applicant_erasure.sql"].strip() == V019.strip()
    script = (ROOT / "scripts/lab/apply_reporting_migrations.sh").read_text(encoding="utf-8")
    assert "019_applicant_erasure.sql" in script and "019_*)" in script and "erased_at" in script


def test_the_identity_table_stays_out_of_the_cdc_publication():
    cm = yaml.safe_load((ROOT / "platform/storage/operational-db/03-db-init.yaml").read_text(encoding="utf-8"))["data"]
    assert "FOR TABLE loan_applications;" in cm["init-ops-database.sql"]
