"""The latency tiles say they are averages of daily percentiles, not period percentiles (L2-15)."""

from pathlib import Path

SOURCE = (Path(__file__).resolve().parents[3] / "platform/analytics/superset/crs_bi/dashboards/operations.py").read_text(encoding="utf-8")


def test_percentile_tiles_are_labelled_as_daily_averages():
    assert SOURCE.count("Automated decision, p90 (daily average)") == 2
    assert "not the percentile of" in SOURCE

