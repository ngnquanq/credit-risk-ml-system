"""The latency tiles say they are averages of daily percentiles, not period percentiles (L2-15)."""

from pathlib import Path

SOURCE = (Path(__file__).resolve().parents[3] / "platform/analytics/superset/crs_bi/dashboards/operations.py").read_text(encoding="utf-8")


def test_percentile_tiles_are_labelled_as_daily_averages():
    assert SOURCE.count("Automated decision, p90 (daily average)") == 2
    assert "not the percentile of" in SOURCE


def test_a_weighted_average_of_daily_p90s_is_not_the_period_p90():
    # Day 1: 90 fast decisions (p90 1 s). Day 2: 10 slow decisions (p90 100 s).
    days = [(1.0, 90), (100.0, 10)]
    weighted = sum(p * n for p, n in days) / sum(n for _, n in days)
    pooled = sorted([1.0] * 90 + [100.0] * 10)
    period_p90 = pooled[int(0.9 * len(pooled)) - 1]
    assert round(weighted, 1) == 10.9 and period_p90 == 1.0
