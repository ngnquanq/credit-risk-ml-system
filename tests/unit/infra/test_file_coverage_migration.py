"""Migration 017 (bureau segment, input coverage and missing groups in the reporting feed): contract, no PII, wiring."""

from pathlib import Path
import re

import yaml

ROOT = Path(__file__).resolve().parents[3]
SCHEMA = ROOT / "services" / "loan-api" / "schema"
V016 = (SCHEMA / "016_review_outcomes.sql").read_text(encoding="utf-8")
V017 = (SCHEMA / "017_file_coverage.sql").read_text(encoding="utf-8")
CODE = "\n".join(x for x in V017.splitlines() if not x.strip().startswith("--"))
NEW = CODE.split("AS reject_above,")[1].split("FROM application_status_log")[0]  # only the three new columns


def _feed_aliases(sql: str) -> list[str]:
    names = re.findall(r"\bAS (\w+)\b", sql.split("FROM application_status_log")[0])
    return [n for n in names if n != "t"]  # `AS t(c)` is the alias of a row-set function inside a column


def test_017_appends_three_columns_and_keeps_every_existing_one():
    old = _feed_aliases(V016.split("CREATE OR REPLACE VIEW reporting.override_log")[0])
    new = _feed_aliases(V017)
    assert new[: len(old)] == old
    assert new[len(old):] == ["bureau_segment", "feature_coverage", "missing_groups"]


def test_017_values_are_codes_and_numbers_only():
    assert "IN ('no_hit', 'thin', 'thick')" in V017
    assert "feature_coverage' ~ '^(0(\\.[0-9]+)?|1(\\.0+)?)$'" in V017
    assert "'^[a-z][a-z0-9_]{0,31}$'" in V017  # group names are short codes, never free text
    assert "jsonb_typeof(m->'missing_groups') = 'array'" in V017
    for word in ("full_name", "citizen", "phone", "reviewer", "created_by"):
        assert word not in NEW.lower(), word
    assert not re.search(r"\b(DELETE|UPDATE|TRUNCATE|DROP|GRANT)\b", CODE, re.I)


def test_017_is_in_the_init_configmap_and_the_apply_script():
    cm = yaml.safe_load((ROOT / "platform/storage/operational-db/03-db-init.yaml").read_text(encoding="utf-8"))["data"]
    assert "\\i /schemas/017_file_coverage.sql" in cm["init-ops-database.sql"]
    assert cm["017_file_coverage.sql"].strip() == V017.strip()
    script = (ROOT / "scripts/lab/apply_reporting_migrations.sh").read_text(encoding="utf-8")
    assert "017_file_coverage.sql" in script
    assert "017_*) feed_has bureau_segment feature_coverage missing_groups" in script


def test_the_recorder_keeps_the_scoring_fields_the_feed_reads():
    recorder = (ROOT / "services/loan-api/src/decisions/recorder.py").read_text(encoding="utf-8")
    for key in ("feature_coverage", "missing_groups", "bureau_segment", "feature_bin_codes"):  # bin codes feed CSI
        assert f'"{key}"' in recorder


def test_the_warehouse_sync_carries_the_new_columns():
    sync = (ROOT / "ml_data_mart/scripts/decision_reporting_sync.py").read_text(encoding="utf-8")
    for column in ("bureau_segment", "feature_coverage", "missing_groups"):
        assert f'"{column}"' in sync
        assert f"ADD COLUMN IF NOT EXISTS {column} " in sync
