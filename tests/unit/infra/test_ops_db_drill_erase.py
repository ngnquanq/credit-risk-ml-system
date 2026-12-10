"""Safety contract for the destructive ops database erasure drill."""

import importlib.util
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[3] / "scripts/lab/ops_db_drill_erase.py"
SPEC = importlib.util.spec_from_file_location("ops_db_drill_erase", SCRIPT)
DRILL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DRILL)


def test_drill_requires_explicit_public_id():
    with pytest.raises(SystemExit) as exc:
        DRILL.parse_args([])
    assert exc.value.code == 2


def test_drill_rejects_malformed_public_id():
    with pytest.raises(SystemExit) as exc:
        DRILL.parse_args(["--public-id", "not-a-uuid"])
    assert exc.value.code == 2


def test_drill_normalizes_explicit_public_id():
    args = DRILL.parse_args(["--public-id", "ABCDEFAB-1234-5678-9ABC-DEF012345678"])
    assert args.public_id == "abcdefab-1234-5678-9abc-def012345678"


def test_target_lookup_requires_exact_synthetic_and_eligible_applicant():
    source = SCRIPT.read_text()
    assert "WHERE a.public_id = :public_id" in source
    assert "a.sk_id_curr LIKE :synthetic_prefix" in source
    assert 'f"{SYNTHETIC_CUSTOMER_PREFIX}%"' in source
    assert "i.erased_at IS NULL" not in source
    assert "NOT EXISTS (SELECT 1 FROM review_lease" in source
    assert "ORDER BY a.created_at ASC LIMIT 1" not in source
    assert "refusing erasure" in source


def test_audit_actor_uses_a_realm_allowed_by_the_deployed_schema():
    schema = SCRIPT.parents[2] / "services/loan-api/schema/audit/001_audit_event.sql"
    schema_source = schema.read_text()
    allowed_realms = {"staff", "customers", "service"}

    assert "ACTOR_REALM = \"service\"" in SCRIPT.read_text()
    assert 'ACTOR_ROLES = ("ops",)' in SCRIPT.read_text()
    assert 'actor_realm=ACTOR_REALM' in SCRIPT.read_text()
    assert 'actor_roles=ACTOR_ROLES' in SCRIPT.read_text()
    assert "actor_realm   VARCHAR(16) NOT NULL CHECK (actor_realm IN ('staff', 'customers', 'service'))" in schema_source
    assert DRILL.ACTOR_REALM in allowed_realms


def test_same_exact_fixture_can_retry_after_erasure_commits_before_audit():
    source = SCRIPT.read_text()
    lookup = source.split("SELECT a.public_id", 1)[1].split("\"\"\"),", 1)[0]

    # The application service commits and leaves an identity tombstone before the
    # audit write. Let that same explicitly supplied UUID resolve on retry so the
    # service's idempotent already_erased result can be audited and returned.
    assert "JOIN applicant_identity i ON i.customer_ref = a.sk_id_curr" in lookup
    assert "erased_at IS NULL" not in lookup
    assert "WHERE a.public_id = :public_id" in lookup
    assert "result = await erase_applicant(db, row, ACTOR, _document_store())" in source
    assert '"already_erased": result.already_erased' in source
