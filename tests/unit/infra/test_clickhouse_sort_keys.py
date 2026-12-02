"""ClickHouse lookup tables must be physically ordered by their lookup key."""

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
INIT_MANIFEST = ROOT / "platform/analytics/data-warehouse/02-clickhouse-init.yaml"
MART_DIR = ROOT / "ml_data_mart/models/mart"
# Daily aggregate marts hold a few rows per day and are read by date; they have no SK_ID_CURR column.
DATE_ORDERED = {
    "mart_status_history_daily.sql": "(status_date, status)",
    "mart_decision_reporting_daily.sql": "(recorded_date, record_kind)",
    "mart_decision_mix_daily.sql": "(decision_date, model_version, channel, bureau_segment)",
    "mart_final_score_daily.sql": "(decision_date, model_version, score_bin_order)",
    "mart_override_matrix_daily.sql": "(decision_date, model_version, recommendation, final_disposition)",
    "mart_reason_codes_daily.sql": "(decision_date, model_version, outcome, reason_code)",
    "mart_review_outcomes_daily.sql": "(decision_date, model_version, channel, model_lean, final_disposition)",
    "mart_challenger_swap_daily.sql": "(decision_date, model_version, challenger_version, champion_decision, challenger_decision)",
    "mart_challenger_agreement_daily.sql": "(decision_date, model_version, challenger_version)",
}
MIGRATION = ROOT / "scripts/lab/clickhouse_sort_keys.sh"

RAW_TABLE_KEYS = {
    "application_train": "SK_ID_CURR",
    "application_test": "SK_ID_CURR",
    "previous_application": "SK_ID_CURR",
    "installments_payments": "SK_ID_CURR",
    "pos_cash_balance": "SK_ID_CURR",
    "credit_card_balance": "SK_ID_CURR",
    "external_score": "SK_ID_CURR",
    "bureau": "SK_ID_CURR",
    "bureau_balance": "SK_ID_BUREAU",
}


def test_csv_lookup_tables_declare_sort_keys_and_make_them_non_nullable():
    manifest = INIT_MANIFEST.read_text(encoding="utf-8")

    assert "ORDER BY tuple()" not in manifest
    assert 'local sort_key="$4"' in manifest
    assert "Missing sort key ${sort_key}" in manifest
    assert r"Nullable\(" in manifest and "substr(type, 10, length(type) - 10)" in manifest
    assert "allow_nullable_key" not in manifest
    for table, key in RAW_TABLE_KEYS.items():
        assert re.search(rf'\.csv:{table}:{key}"', manifest), f"{table} must use {key}"


def test_every_mart_is_a_mergetree_ordered_by_sk_id_curr():
    marts = sorted(MART_DIR.glob("*.sql"))

    assert marts
    for mart in marts:
        model = mart.read_text(encoding="utf-8")
        if mart.name in DATE_ORDERED:
            assert f"order_by='{DATE_ORDERED[mart.name]}'" in model, mart.name
        else:
            assert re.search(r"\border_by\s*=\s*['\"]SK_ID_CURR['\"]", model), mart.name
        assert re.search(r"\bengine\s*=\s*['\"]MergeTree\(\)['\"]", model), mart.name


def test_existing_cluster_migration_covers_raw_tables_and_checks_the_swap():
    script = MIGRATION.read_text(encoding="utf-8")

    assert 'CLICKHOUSE_HOST:?' in script
    assert "system.tables" in script and "sorting_key" in script
    assert "EXCHANGE TABLES" in script
    assert "source_rows" in script and "sorted_rows" in script
    assert "allow_nullable_key" not in script
    assert "dbt" in script.lower()
    for table, key in RAW_TABLE_KEYS.items():
        database = "application_external" if table in {"external_score", "bureau", "bureau_balance"} else "application_dwh"
        assert f'"{database}:{table}:{key}"' in script
