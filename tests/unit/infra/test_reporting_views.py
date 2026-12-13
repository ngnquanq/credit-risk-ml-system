"""Static checks on the BI reporting migrations (012 views and grants, 013 reason codes)."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
SCHEMA = ROOT / "services" / "loan-api" / "schema"
V012 = (SCHEMA / "012_reporting_views.sql").read_text(encoding="utf-8")
V013 = (SCHEMA / "013_decision_reporting_reason_codes.sql").read_text(encoding="utf-8")
V014 = (SCHEMA / "014_reporting_feed_refs.sql").read_text(encoding="utf-8")

VIEWS = {
    "submission_hourly": ["submission_hour", "channel", "branch_id", "submissions"],
    "submission_daily": ["submission_date", "channel", "branch_id", "submissions", "last_submission_at"],
    "review_queue_now": ["age_bucket", "bucket_order", "applications", "oldest_wait_seconds", "reason"],
    "time_to_decision_daily": ["decision_date", "lane", "decided", "p50_seconds", "p90_seconds", "p99_seconds",
                               "over_target", "target_seconds"],
    "decision_outcomes_daily": ["decision_date", "channel", "branch_id", "decided", "automated", "approved",
                                "rejected", "manual_review", "scoring_unavailable", "errors"],
    "freshness": ["source", "as_of"],
}
PII = ("birth_date", "code_gender", "citizen", "full_name", "phone", "address", "document_id", "applicant_sub",
       "public_id", "sk_id_curr", "created_by_sub", "amt_", "name_")


def _view(name: str) -> str:
    match = re.search(rf"CREATE OR REPLACE VIEW reporting\.{name} AS(.*?);\n", V012, re.S)
    assert match, name
    return match.group(1)


def _output_columns(body: str) -> list[str]:
    """Aliases of the final SELECT list (the last top-level SELECT of the view)."""
    final = body[body.rindex("\nSELECT ") if "\nSELECT " in body else 0:]
    final = final.split("\nFROM ")[0]
    return re.findall(r"\bAS (\w+)\s*(?:,|$)", re.sub(r"\([^()]*\)", "()", re.sub(r"\([^()]*\)", "()", final)),
                      re.M)


def test_every_contract_view_exists_with_its_columns():
    for name, columns in VIEWS.items():
        found = _output_columns(_view(name))
        for column in columns:
            assert column in found or re.search(rf"\bAS {column}\b", _view(name)), f"{name}.{column}"


def test_views_expose_no_personal_data():
    for name in VIEWS:
        body = _view(name)
        # the only place an application key may appear is inside an aggregate or a join, never as an output alias
        assert not re.search(r"\bAS (sk_id_curr|application_key|public_id)\b", body), name
        select_lists = " ".join(re.findall(r"SELECT(.*?)\bFROM\b", body, re.S))
        for word in PII:
            if word == "sk_id_curr":
                continue
            assert word not in select_lists.lower(), f"{name} selects {word}"
    code = "\n".join(x for x in V012.splitlines() if not x.strip().startswith("--"))
    assert "applicant_identity" not in code and "case_note" not in code


def test_percentiles_and_targets():
    body = _view("time_to_decision_daily")
    for q in ("0.5", "0.9", "0.99"):
        assert f"percentile_cont({q})" in body
    assert "WHEN 'automated' THEN 10 ELSE 28800" in body
    assert "s.automated_decision\n" in body and "s.created_by <> 'decision-recorder'" in body


def test_reader_role_is_read_only_and_granted_each_view():
    code = "\n".join(x for x in V012.splitlines() if not x.strip().startswith("--"))
    assert "CREATE ROLE crs_superset_reader LOGIN" in code and "PASSWORD" not in code.upper()
    assert "default_transaction_read_only = on" in V012
    assert "REVOKE ALL ON SCHEMA reporting FROM PUBLIC" in V012
    assert "GRANT USAGE ON SCHEMA reporting TO crs_superset_reader" in V012
    grant = re.search(r"GRANT SELECT ON (.*?)TO crs_superset_reader;", V012, re.S).group(1)
    for name in VIEWS:
        assert f"reporting.{name}" in grant
    assert not re.search(r"GRANT\s+(INSERT|UPDATE|DELETE|ALL)", V012, re.I)
    assert "public." not in " ".join(re.findall(r"GRANT[^;]*;", V012, re.S))


def test_migrations_are_idempotent_and_non_destructive():
    for sql in (V012, V013, V014):
        code = "\n".join(x for x in sql.splitlines() if not x.strip().startswith("--")).upper()
        assert not re.search(r"\b(DELETE|UPDATE|TRUNCATE|DROP)\b", code)
    assert "CREATE INDEX IF NOT EXISTS" in V012 and "CREATE SCHEMA IF NOT EXISTS reporting" in V012


def test_013_appends_reason_code_columns_and_keeps_the_feed_columns():
    v011 = (SCHEMA / "011_decision_reporting_feed.sql").read_text(encoding="utf-8")
    old = re.findall(r"\bAS (\w+)\b", v011.split("FROM application_status_log")[0])
    new = re.findall(r"\bAS (\w+)\b", V013.split("FROM application_status_log")[0])
    assert new[: len(old)] == old, "existing columns must keep their position"
    assert new[len(old):][-2:] == ["reason_code_list", "primary_reason"]
    assert "[A-Za-z0-9_.:-]{1,64}" in V013  # codes only: free text is dropped
    assert "m->>'reason' " not in V013 and "AS reason," not in V013


def test_migrations_are_in_the_init_configmap():
    cm = yaml.safe_load((ROOT / "platform/storage/operational-db/03-db-init.yaml").read_text(encoding="utf-8"))["data"]
    for name in ("012_reporting_views.sql", "013_decision_reporting_reason_codes.sql", "014_reporting_feed_refs.sql",
                 "015_reporting_unavailable_reasons.sql"):
        assert f"\\i /schemas/{name}" in cm["init-ops-database.sql"]
        assert cm[name].strip() == (SCHEMA / name).read_text(encoding="utf-8").strip()


def test_lab_script_never_prints_the_password():
    script = (ROOT / "scripts/lab/apply_reporting_migrations.sh").read_text(encoding="utf-8")
    assert "set -euo pipefail" in script and "012_reporting_views.sql" in script
    assert "014_reporting_feed_refs.sql" in script
    assert 'echo "$CRS_OPS_PASSWORD' not in script and "set -x" not in script
    assert "| run" in script  # password goes through stdin


def test_014_appends_channel_and_an_opaque_application_ref_to_the_feed():
    old = re.findall(r"\bAS (\w+)\b", V013.split("FROM application_status_log")[0])
    new = re.findall(r"\bAS (\w+)\b", V014.split("FROM application_status_log")[0])
    assert new[: len(old)] == old and new[len(old):] == ["channel", "application_ref"]
    assert "md5(a.public_id::text) AS application_ref" in V014
    feed = V014.split("CREATE OR REPLACE VIEW reporting.override_log")[0]
    assert not re.search(r"\bAS (sk_id_curr|public_id)\b", feed)
    assert "l.sk_id_curr AS application_key" in feed  # unchanged from 011; the sync never copies it


def test_014_override_log_is_codes_and_role_only_and_granted():
    body = V014.split("CREATE OR REPLACE VIEW reporting.override_log AS")[1].split(";\n")[0]
    cols = ["decided_at", "public_id", "override_direction", "recommendation", "final_disposition", "reason_code",
            "decided_by_role"]
    assert re.findall(r"\bAS (\w+)\s*(?:,|\nFROM)", body.split("\nSELECT h.")[1] if "\nSELECT h." in body else body)[-7:] == cols
    assert "recommendation = 'rejected' AND h.final_disposition = 'approved' THEN 'low_side'" in body
    assert "recommendation = 'approved' AND h.final_disposition = 'rejected' THEN 'high_side'" in body
    assert "[A-Za-z0-9_.:-]{1,64}" in body  # reason code only, never free text
    selected = body.split("\nSELECT h.")[1].split("\nFROM")[0].lower()
    for word in ("reviewer", "created_by", "sk_id_curr", "reason,", "metadata", "name"):
        assert word not in selected, word
    assert "GRANT SELECT ON reporting.override_log TO crs_superset_reader" in V014


def test_clickhouse_user_targets_merge_their_key_and_never_replace_the_configmap():
    makefile = (ROOT / "make/observability-rules.mk").read_text(encoding="utf-8")
    target = makefile.split("k8s-monitoring-clickhouse-user:")[1].split("\nk8s-model-monitoring:")[0]
    assert "kubectl patch cm clickhouse-extra-users" in target and "--type=merge" in target
    assert "create configmap clickhouse-extra-users" not in target and "kubectl apply -f -" not in target.split("monitoring.xml")[0]
    reporting = (ROOT / "make/reporting.mk").read_text(encoding="utf-8")
    assert "kubectl patch cm clickhouse-extra-users" in reporting


def test_every_no_score_reason_counts_as_scoring_unavailable():
    v015 = (SCHEMA / "015_reporting_unavailable_reasons.sql").read_text(encoding="utf-8")
    assert "CREATE OR REPLACE VIEW reporting.decision_outcomes_daily" in v015
    for reason in ("scoring_unavailable", "model_unavailable", "dead_letter"):
        assert f"'{reason}'" in v015


def test_lab_script_skips_every_migration_already_applied():
    import re
    script = (ROOT / "scripts/lab/apply_reporting_migrations.sh").read_text(encoding="utf-8")
    listed = re.search(r"for f in ([^;]+); do", script).group(1).split()
    assert listed == sorted(listed)
    for name in listed:
        assert f"    {name[:4]}*)" in script, f"{name} has no already-applied check"
    assert 'if applied "$f"; then' in script
