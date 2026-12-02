"""Migration 016 (feed bands, override_log.kind) and the review-outcome mart: contract, no PII, wiring."""

from pathlib import Path
import re

import yaml

ROOT = Path(__file__).resolve().parents[3]
SCHEMA = ROOT / "services" / "loan-api" / "schema"
V014 = (SCHEMA / "014_reporting_feed_refs.sql").read_text(encoding="utf-8")
V016 = (SCHEMA / "016_review_outcomes.sql").read_text(encoding="utf-8")
MART = (ROOT / "ml_data_mart/models/mart/mart_review_outcomes_daily.sql").read_text(encoding="utf-8")
CODE = "\n".join(x for x in V016.splitlines() if not x.strip().startswith("--"))


def _feed_aliases(sql: str) -> list[str]:
    return re.findall(r"\bAS (\w+)\b", sql.split("FROM application_status_log")[0])


def test_016_appends_the_bands_to_the_feed_and_keeps_every_existing_column():
    old, new = _feed_aliases(V014.split("CREATE OR REPLACE VIEW reporting.override_log")[0]), _feed_aliases(V016)
    assert new[: len(old)] == old and new[len(old):] == ["approve_below", "reject_above"]
    assert "m->'bands'->>'approve_below'" in V016 and "m->'bands'->>'reject_above'" in V016
    assert "[0-9]+" in V016  # numbers only: a band is never free text


def test_016_override_log_gains_a_trailing_kind_with_the_four_values_and_stays_pii_free():
    body = V016.split("CREATE OR REPLACE VIEW reporting.override_log AS")[1].split(";\n")[0]
    final = body[body.rindex("\nSELECT p."):].split("\nFROM")[0]
    assert re.findall(r"\bAS (\w+)\b", final)[-8:] == [
        "decided_at", "public_id", "override_direction", "recommendation", "final_disposition", "reason_code",
        "decided_by_role", "kind"]
    for kind in ("low_side_override", "high_side_override", "approved_against_lean", "rejected_against_lean"):
        assert f"'{kind}'" in final
    for word in ("reviewer", "created_by", "sk_id_curr", "metadata", "name", "score", "approve_below"):
        assert word not in final.lower().replace("decided_by_role", ""), word
    assert "[A-Za-z0-9_.:-]{1,64}" in body  # reason code only
    assert "GRANT SELECT ON reporting.override_log TO crs_superset_reader" in V016
    assert not re.search(r"\b(DELETE|UPDATE|TRUNCATE|DROP|GRANT\s+(INSERT|UPDATE|DELETE|ALL))\b", CODE, re.I)


def test_016_lean_rule_is_the_band_midpoint_and_orientation_aware():
    assert "(u.approve_below + u.reject_above) / 2" in V016
    assert "'higher_is_safer', 'higher_is_better'" in V016 and "'unscored'" in V016
    assert "(r.approve_below + r.reject_above) / 2" in MART and "'higher_is_safer', 'higher_is_better'" in MART


def test_016_is_in_the_init_configmap_and_the_apply_script():
    cm = yaml.safe_load((ROOT / "platform/storage/operational-db/03-db-init.yaml").read_text(encoding="utf-8"))["data"]
    assert "\\i /schemas/016_review_outcomes.sql" in cm["init-ops-database.sql"]
    assert cm["016_review_outcomes.sql"].strip() == V016.strip()
    script = (ROOT / "scripts/lab/apply_reporting_migrations.sh").read_text(encoding="utf-8")
    assert "016_review_outcomes.sql" in script


def test_mart_outputs_exactly_the_contract_columns_and_no_identifier():
    sql = re.sub(r"\{#.*?#\}|\{\{.*?\}\}", "", MART, flags=re.S)
    final = sql[sql.rindex("\nSELECT\n"):].split("\nFROM paired")[0]
    names = [re.split(r"\s+AS\s+", p.strip())[-1].strip() if " AS " in p else p.strip()
             for p in re.split(r",\s*(?![^()]*\))", final.replace("\nSELECT", ""))]
    assert names == ["decision_date", "model_version", "channel", "model_lean", "final_disposition", "applications",
                     "top_reason_code"]
    selected = final.lower()
    assert "application_ref" not in selected and "application_key" not in MART.lower()
    assert "recommendation = 'manual_review'" in MART and "toDate(recorded_at, 'UTC')" in MART
    assert "{{ source('decision_reporting', 'decision_reporting_feed') }} FINAL" in MART


def test_mart_schema_tests_and_registration():
    schema = yaml.safe_load((ROOT / "ml_data_mart/models/mart/schema.yml").read_text(encoding="utf-8"))
    model = next(m for m in schema["models"] if m["name"] == "mart_review_outcomes_daily")
    columns = {c["name"]: c for c in model["columns"]}
    assert set(columns) == {"decision_date", "model_version", "channel", "model_lean", "final_disposition", "applications", "top_reason_code"}
    for name, column in columns.items():
        if name != "top_reason_code":  # nullable-by-nature descriptive column, declared for the contract only
            assert "not_null" in str(column["tests"])

    def accepted(name):
        return next(t for t in columns[name]["tests"] if isinstance(t, dict))["accepted_values"]["values"]

    assert accepted("model_lean") == ["approve", "reject", "unscored"]
    assert accepted("final_disposition") == ["approved", "rejected"]
    assert any("unique_combination_of_columns" in str(t) for t in model["tests"])
    warehouse = (ROOT / "services/warehouse-orchestration/warehouse_refresh.py").read_text(encoding="utf-8")
    assert '"mart_review_outcomes_daily"' in warehouse


def test_sync_carries_the_bands_to_clickhouse():
    sync = (ROOT / "ml_data_mart/scripts/decision_reporting_sync.py").read_text(encoding="utf-8")
    for column in ("approve_below", "reject_above"):
        assert f'"{column}"' in sync and f"ADD COLUMN IF NOT EXISTS {column} Nullable(Float64)" in sync
