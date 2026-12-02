"""Pin the unit of every published ratio on both sides: the job that writes it and the Superset chart that formats it.

Fractions (0..1) are shown with a percent number format; the two `_pct` columns are published as percent (0..100),
so the chart divides by 100 before the percent format. A change on either side fails here.
"""

import sys
from pathlib import Path

import numpy as np
import pytest

from monitoring import publish as monitoring_publish
from reporting_publish import holdout

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "platform/analytics/superset"))

from crs_bi.dashboards import ALL  # noqa: E402


def _chart(key):
    return next(c for d in ALL for c in d.charts() if c.key == key)


def _metric_sql(chart, label):
    return next(m["sqlExpression"] for m in chart.params["metrics"] if m["label"] == label)


def _report():
    return {
        "model_version": "7", "decisions": {"events": 10},
        "score_psi": {"psi": 0.05, "expected_share": [0.25, 0.75], "actual_share": [0.5, 0.5]},
        "shadow": {"psi": 0.02, "band_agreement_rate": 0.93, "versions": ["8"]},
        "csi": {"mean_missing_rate": 0.04, "ranked": [
            {"feature": "f", "csi": 0.12, "missing_rate": 0.07, "expected_missing_rate": 0.05}]},
        "overrides": {}, "generated_at": "2026-12-01T00:00:00+00:00",
    }


def test_publishers_write_pct_columns_as_percent_and_rates_as_fractions(monkeypatch):
    monkeypatch.setattr(monitoring_publish, "report_date", lambda report: "2026-12-01")
    report = _report()
    bins = monitoring_publish.stability_bin_rows(report, {"edges": [0.1]})
    assert [(r["expected_pct"], r["actual_pct"]) for r in bins] == [(25.0, 50.0), (75.0, 50.0)]  # percent, 0..100
    assert sum(r["actual_pct"] for r in bins) == pytest.approx(100.0)
    # the index is computed from fractions, so its sum is the PSI itself and carries no unit
    assert sum(r["index_value"] for r in bins) == pytest.approx(0.25 * np.log(2) + 0.25 * np.log(1.5))

    summary = monitoring_publish.summary_row(report)
    assert summary["band_agreement"] == 0.93 and summary["input_missing_rate"] == 0.04  # fractions
    feature = monitoring_publish.feature_rows(report)[0]
    assert (feature["csi"], feature["missing_rate"], feature["dev_missing_rate"]) == (0.12, 0.07, 0.05)  # index, fractions

    y = np.array([1, 0] * 50)
    proba = np.linspace(1, 0, 100)
    gains = holdout.gains_rows(y, proba, "7")
    assert all(0.0 <= r["bad_rate"] <= 1.0 for r in gains)  # fraction
    assert gains[-1]["cum_bad_pct"] == pytest.approx(100.0)  # percent


def test_superset_formats_match_those_units():
    sst = _chart("sst")
    assert _metric_sql(sst, "Expected") == "AVG(expected_pct) / 100"
    assert _metric_sql(sst, "Actual") == "AVG(actual_pct) / 100"
    assert _metric_sql(sst, "A - E").endswith(") / 100")
    cfg = sst.params["column_config"]
    assert [cfg[k]["d3NumberFormat"] for k in ("Expected", "Actual")] == [".1%", ".1%"]
    assert cfg["A - E"]["d3NumberFormat"] == "+.1%" and cfg["Index"]["d3NumberFormat"] == ".4f"

    assert _chart("csi").params["column_config"]["CSI"]["d3NumberFormat"] == ".3f"  # an index, not a share
    assert _chart("dev_bad_rate").params["y_axis_format"] == ".1%"  # bad_rate is a fraction

    coverage = _chart("kpi_coverage")
    assert "100 * argMax(mean_feature_coverage" in _metric_sql(coverage, "cov")
    assert "{{cov}}%" in coverage.params["handlebarsTemplate"]
    shadow = _chart("kpi_shadow")
    assert "100 * argMax(band_agreement" in _metric_sql(shadow, "agreement")
    assert "{{agreement}}%" in shadow.params["handlebarsTemplate"]
