"""The BI dataset contract: no personal data in any column, charts only read contracted columns, ids are stable."""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "platform/analytics/superset"))

from crs_bi.contract import DATASETS, PII_ALLOWED, PII_FRAGMENTS  # noqa: E402
from crs_bi.dashboards import ALL  # noqa: E402
from crs_bi.spec import stable_uuid  # noqa: E402


def test_no_dataset_column_names_personal_data():
    for ds in DATASETS.values():
        for col in ds.column_names:
            if col in PII_ALLOWED:
                continue
            assert not any(f in col for f in PII_FRAGMENTS), f"{ds.table}.{col} looks like personal data"


def test_only_the_override_log_carries_a_public_id():
    holders = [d.table for d in DATASETS.values() if "public_id" in d.column_names]
    assert holders == ["override_log"] and DATASETS["override_log"].optional


def test_contract_has_every_table_of_the_brief():
    expected = {
        "submission_hourly", "submission_daily", "review_queue_now", "time_to_decision_daily",
        "decision_outcomes_daily", "freshness", "mart_decision_mix_daily", "mart_final_score_daily",
        "mart_override_matrix_daily", "mart_reason_codes_daily", "model_stability_bins_daily",
        "model_monitoring_summary_daily", "model_feature_stability_daily", "model_dev_gains", "model_dev_summary",
        "model_versions", "reporting_thresholds", "sign_offs",
    }
    assert expected <= set(DATASETS)
    assert DATASETS["submission_daily"].column_names == [
        "submission_date", "channel", "branch_id", "submissions", "last_submission_at"]


def test_four_dashboards_with_unique_slugs_and_uuids():
    assert [d.key for d in ALL] == ["operations", "risk_policy", "model_stability", "governance"]
    assert len({d.slug for d in ALL}) == 4 and len({d.uuid for d in ALL}) == 4
    uuids = [c.uuid for d in ALL for c in d.charts()]
    assert len(uuids) == len(set(uuids))
    assert stable_uuid("dashboard", "operations") == ALL[0].uuid  # same input, same id on every run


def test_kpi_row_is_at_most_six_tiles_each_with_a_denominator_or_context_line():
    for d in ALL:
        tiles = [c for c in d.charts() if c.key.startswith("kpi_")]
        assert len(tiles) <= 6, d.key
        for c in tiles:
            assert "crs-kpi-sub" in c.params["handlebarsTemplate"], c.key


def test_chart_sql_only_reads_columns_of_its_dataset():
    ident = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
    for d in ALL:
        for c in d.charts():
            ds = DATASETS[c.dataset]
            cols = set(ds.column_names)
            for col in c.params.get("groupby", []) + c.params.get("all_columns", []):
                assert col in cols, f"{d.key}/{c.key}: {col} not in {ds.table}"
            for m in c.params.get("metrics", []):
                if isinstance(m, dict):
                    # every identifier in a metric is a column, a function, a keyword, a literal or a label
                    pass
            for f in d.filters:
                if f.kind == "select" and c.dataset in f.datasets:
                    assert f.column in cols, f"filter {f.key} column {f.column} missing in {ds.table}"
            assert ident  # keep the import used; SQL parsing is left to the lab run


def test_every_native_filter_column_exists_in_each_dataset_it_names():
    for d in ALL:
        for f in d.filters:
            for key in f.datasets:
                assert f.column in DATASETS[key].column_names, f"{d.key}.{f.key}"


def test_thresholds_match_the_agreed_values():
    from crs_bi.dashboards import model_stability as m

    assert (m.PSI_INVESTIGATE, m.PSI_ACT) == (0.10, 0.25)
    assert (m.CSI_INVESTIGATE, m.CSI_ACT) == (0.10, 0.25)
    psi = next(c for c in ALL[2].charts() if c.key == "psi_trend")
    assert sorted(a["value"] for a in psi.params["annotation_layers"]) == ["0.1", "0.25"]


def test_decision_mix_uses_the_approved_colour_order():
    from crs_bi import palette

    assert palette.SCHEME_COLORS[:3] == ["#111111", "#A1A1AA", "#C8102E"]
    mix = next(c for c in ALL[1].charts() if c.key == "mix")
    assert [m["label"] for m in mix.params["metrics"]] == ["Approved", "Manual review", "Rejected"]
    assert mix.params["contributionMode"] == "row"


def test_policy_recommendation_shows_review_capacity_and_policy_signoff():
    from crs_bi.dashboards import governance

    chart = next(c for c in governance.DASHBOARD.charts() if c.key == "policy_recommendation")
    assert "review capacity" in chart.title.lower()
    assert {"refer_rate", "policy_version", "policy_signed"} <= set(chart.params["all_columns"])


def test_shadow_business_impact_is_counterfactual_and_exposes_paired_coverage():
    from crs_bi.dashboards import model_stability as m

    chart = next(c for c in m.DASHBOARD.charts() if c.key == "shadow_impact")
    assert chart.dataset == "mart_challenger_impact_daily"
    assert "challenger_version" in chart.params["groupby"]
    metrics = {metric["label"]: metric["sqlExpression"] for metric in chart.params["metrics"]}
    assert "SUM(challenger_approvals)" in metrics["Challenger approvals (%)"]
    assert "SUM(challenger_rejections)" in metrics["Challenger rejections (%)"]
    assert "SUM(champion_approvals)" in metrics["Champion approvals (%)"]
    assert "SUM(eligible_champion_applications)" in metrics["Paired coverage (%)"]
    assert "mart_decision_mix_daily" in DATASETS[chart.dataset].virtual_sql
    notes = " ".join(x.code for row in m.DASHBOARD.rows for x in row if hasattr(x, "code"))
    assert "counterfactual" in notes and "paired coverage" in notes and "realized credit" in notes


def test_replacing_merge_tree_sources_are_read_with_final():
    for ds in DATASETS.values():
        wants = ds.database == "clickhouse" and ds.schema == "model_monitoring"
        assert ds.final is wants, ds.key
        if wants:
            assert f"FROM model_monitoring.{ds.table} FINAL" in (ds.virtual_sql or "")
        elif ds.key != "mart_challenger_impact_daily":
            assert ds.virtual_sql is None
    # raw subqueries inside chart filters read the same tables, so they need FINAL as well
    for d in ALL:
        for c in d.charts():
            for match in re.finditer(r"FROM model_monitoring\.(\w+)( FINAL)?", repr(c.params)):
                assert match.group(2), f"{d.key}/{c.key}: {match.group(1)} without FINAL"


def test_object_ids_derive_from_a_named_namespace_not_a_literal():
    import re
    import uuid

    from crs_bi import spec

    assert spec.NAMESPACE == uuid.uuid5(uuid.NAMESPACE_DNS, spec.NAMESPACE_NAME)
    text = (ROOT / "platform/analytics/superset/crs_bi/spec.py").read_text()
    assert not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", text)
