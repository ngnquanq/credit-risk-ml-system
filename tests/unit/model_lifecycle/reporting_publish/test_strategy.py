"""Strategy curve, anchors and the policy_versions row on a toy holdout (Siddiqi ch. 12)."""

from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

from monitoring import clickhouse_writer, publish
from reporting_publish import main as job, strategy
from scoring import policy
from serving_bundle import policy as shared_policy, reporting

REPO = Path(__file__).resolve().parents[4]
POLICY = REPO / "contracts" / "policy" / "credit_policy.yaml"
NOW = datetime(2026, 12, 2, tzinfo=timezone.utc)


def test_publisher_and_legacy_imports_use_shared_helpers(monkeypatch):
    monkeypatch.setenv("CLICKHOUSE_HOST", "clickhouse")
    monkeypatch.setenv("CLICKHOUSE_PORT", "8123")
    monkeypatch.setenv("CLICKHOUSE_WRITER_USER", "writer")
    monkeypatch.setenv("CLICKHOUSE_WRITER_PASSWORD", "test")

    assert type(job._writer()) is clickhouse_writer.ClickHouseWriter is reporting.ClickHouseWriter
    assert publish.range_labels is reporting.range_labels
    assert [row["score_range"] for row in job.holdout.bin_edge_rows({"edges": [0.25]}, "7")] == [
        "<= 0.250", "> 0.250",
    ]
    assert policy.load_policy_file is shared_policy.load_policy_file
    assert strategy.read_policy(POLICY)["policy_version"] == policy.load_policy_file(POLICY).policy_version


def toy():
    """1000 applications with scores 0.001 .. 0.999 and a bad rate equal to the score on average (deterministic)."""
    p = (np.arange(1000) + 0.5) / 1000
    y = ((np.arange(1000) * 0.6180339887) % 1.0 < p).astype(int)
    return y, p


def test_cutoffs_run_from_two_to_sixty_percent_in_steps_of_one():
    c = strategy.candidate_cutoffs()
    assert c[0] == 0.02 and c[-1] == 0.60 and len(c) == 59
    assert all(abs((b - a) - 0.01) < 1e-9 for a, b in zip(c, c[1:]))


def test_curve_maths_and_current_markers():
    y, p = toy()
    rows = strategy.curve_rows(y, p, "7", approve_below=0.25, reject_above=0.35)
    by = {r["cutoff"]: r for r in rows}
    r = by[0.30]
    assert r["approve_rate"] == pytest.approx(0.30)                      # scores 0.0005 .. 0.2995
    assert r["bad_rate_approved"] == pytest.approx(y[p < 0.30].mean())
    assert r["refer_rate"] == pytest.approx(0.10, abs=0.002)              # width stays the current 0.10
    assert [c for c, x in by.items() if x["is_current_approve_below"]] == [0.25]
    assert [c for c, x in by.items() if x["is_current_reject_above"]] == [0.35]
    approve = [x["approve_rate"] for x in rows]
    assert approve == sorted(approve)                                     # a higher cutoff never approves fewer
    assert set(rows[0]) == {"model_version", "cutoff", "approve_rate", "bad_rate_approved", "refer_rate",
                            "is_current_approve_below", "is_current_reject_above"}


def test_empty_approval_has_no_bad_rate_and_bad_input_is_refused():
    rows = strategy.curve_rows([1, 0, 1, 0], [0.9, 0.8, 0.7, 0.95], "7", approve_below=0.25, reject_above=0.35, cutoffs=[0.02])
    assert rows[0]["approve_rate"] == 0 and rows[0]["bad_rate_approved"] is None
    with pytest.raises(ValueError):
        strategy.curve_rows([1, 2], [0.1, 0.2], "7", approve_below=0.25, reject_above=0.35)
    with pytest.raises(ValueError):
        strategy.curve_rows([1], [0.1, 0.2], "7", approve_below=0.25, reject_above=0.35)


def test_anchors_hold_one_side_and_never_beat_the_current_point_on_the_other():
    y, p = toy()
    rows = {r["anchor"]: r for r in strategy.recommendation_rows(y, p, "7", approve_below=0.25, reject_above=0.35, now=NOW)}
    cur = rows[strategy.ANCHOR_CURRENT]
    assert cur["approve_below"] == 0.25 and cur["approve_rate"] == pytest.approx(0.25)
    keep_a = rows[strategy.ANCHOR_KEEP_APPROVAL]
    assert keep_a["approve_rate"] >= cur["approve_rate"] - strategy.APPROVAL_TOLERANCE
    assert keep_a["bad_rate_approved"] <= cur["bad_rate_approved"] + 1e-9
    keep_b = rows[strategy.ANCHOR_KEEP_BAD_RATE]
    assert keep_b["bad_rate_approved"] <= cur["bad_rate_approved"] + strategy.BAD_RATE_TOLERANCE
    assert keep_b["approve_rate"] >= cur["approve_rate"] - 1e-9
    assert strategy.ANCHOR_REVIEW_CAPACITY not in rows                       # no capacity configured, no anchor
    assert all(r["generated_at"] == "2026-12-02 00:00:00" and r["model_version"] == "7" for r in rows.values())


def test_anchors_find_a_better_cutoff_when_the_score_is_informative():
    # bads sit only above 0.30: a cutoff of 0.30 approves more with the same (zero) bad rate than the current 0.25
    p = (np.arange(1000) + 0.5) / 1000
    y = (p > 0.30).astype(int)
    rows = {r["anchor"]: r for r in strategy.recommendation_rows(y, p, "7", approve_below=0.25, reject_above=0.35, now=NOW)}
    assert rows[strategy.ANCHOR_KEEP_BAD_RATE]["approve_below"] == pytest.approx(0.30)
    assert rows[strategy.ANCHOR_KEEP_BAD_RATE]["approve_rate"] > rows[strategy.ANCHOR_CURRENT]["approve_rate"]
    assert rows[strategy.ANCHOR_KEEP_APPROVAL]["bad_rate_approved"] == 0.0


def test_review_capacity_gives_the_widest_band_that_fits():
    y, p = toy()
    rows = {r["anchor"]: r for r in strategy.recommendation_rows(
        y, p, "7", approve_below=0.25, reject_above=0.35, underwriter_capacity_per_day=60, expected_daily_volume=1000, now=NOW)}
    cap = rows[strategy.ANCHOR_REVIEW_CAPACITY]
    assert cap["approve_below"] == 0.25 and cap["refer_rate"] <= 0.06 + 1e-9
    assert cap["refer_rate"] == pytest.approx(0.06, abs=0.002) and cap["reject_above"] == pytest.approx(0.31, abs=0.002)
    assert strategy.widest_band_within(p, 0.25, 0.0) == 0.25
    assert strategy.widest_band_within(p, 0.25, 1.0) <= 0.99


def test_policy_file_is_published_as_proposed_not_signed():
    row = strategy.policy_version_rows(strategy.read_policy(POLICY))[0]
    assert (row["approve_below"], row["reject_above"]) == (0.25, 0.35)
    assert row["is_signed"] == 0 and row["signed_off_at"] is None and "proposed" in row["signed_off_by"]
    assert row["effective_from"] == "2026-12-01"


def test_signed_policy_row():
    row = strategy.policy_version_rows({"policy_version": "v2", "approve_below": 0.2, "reject_above": 0.3, "effective_from": "2027-01-01",
                                        "signed_off_by": "Chief Risk Officer", "signed_off_at": "2026-12-20T09:00:00Z", "rationale": "a\n b"})[0]
    assert row["is_signed"] == 1 and row["signed_off_at"] == "2026-12-20 09:00:00" and row["rationale"] == "a b"


class Writer:
    def __init__(self):
        self.tables = {}

    def insert(self, table, rows):
        self.tables[table] = list(rows)
        return len(rows)


def test_policy_part_needs_no_registry_and_writes_the_live_table():
    w = Writer()
    ns = job.build_parser().parse_args(["--parts", "policy", "--policy-file", str(POLICY)])
    result = job.run(ns, writer=w)
    assert not result["failed"] and len(w.tables["policy_versions"]) == 1


def test_strategy_without_a_holdout_fails_that_part_only():
    w = Writer()
    ns = job.build_parser().parse_args(["--parts", "policy,strategy", "--policy-file", str(POLICY)])
    from types import SimpleNamespace

    client = SimpleNamespace(get_registered_model=lambda name: SimpleNamespace(aliases={}))
    result = job.run(ns, writer=w, client=client)
    assert "policy" in result["written"] and "strategy" in result["failed"]


def test_recommendation_rows_carry_the_policy_version_and_sign_off_state():
    y = [0, 1, 0, 0, 1, 0, 0, 1] * 10
    proba = [0.05, 0.6, 0.1, 0.2, 0.4, 0.3, 0.15, 0.7] * 10
    rows = strategy.recommendation_rows(y, proba, "7", approve_below=0.25, reject_above=0.35,
                                        policy_version="2026-12-baseline", policy_signed=False)
    assert rows and all(r["policy_version"] == "2026-12-baseline" and r["policy_signed"] == 0 for r in rows)
