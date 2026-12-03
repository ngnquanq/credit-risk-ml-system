import json

import numpy as np
import pytest

from monitoring import clickhouse_writer, events, publish, report as rep
from validation import bins

rng = np.random.default_rng(3)
SCORE_SPEC = bins.score_bins(rng.beta(2, 20, 10_000))


def build(scores, shadow=False):
    raw = []
    for i, p in enumerate(scores):
        e = {"event_id": f"e{i}", "sk_id_curr": str(i), "band": "APPROVE", "status": "approved", "probability": float(p), "model_version": "7"}
        if shadow:
            e["shadow"] = {"version": "8", "probability": float(p), "band": "APPROVE"}
        raw.append(e)
    parsed, dups = events.dedupe(events.parse_event(r) for r in raw)
    return rep.build_report(parsed, model_version="7", score_spec=SCORE_SPEC, feature_spec=None, duplicates_dropped=dups,
                            override_rows=[{"outcome": "approved", "model_version": "7", "score": 0.2},
                                           {"outcome": "rejected", "model_version": "7", "score": 0.4},
                                           {"outcome": "approved", "model_version": "7", "score": 0.5, "kind": "override"}])


class FakeWriter:
    def __init__(self):
        self.tables = {}

    def insert(self, table, rows):
        self.tables.setdefault(table, []).extend(rows)
        return len(rows)


def test_rows_follow_the_table_contract_and_hold_no_identifiers():
    report = build(rng.beta(4, 12, 3000), shadow=True)
    writer = FakeWriter()
    written = publish.publish(report, SCORE_SPEC, writer)
    summary = writer.tables["model_monitoring_summary_daily"][0]
    assert set(summary) == {"report_date", "model_version", "events", "score_psi", "shadow_version", "shadow_psi",
                            "band_agreement", "input_missing_rate", "low_side_overrides", "high_side_overrides", "reviewed",
                            "eligible_share", "mean_feature_coverage", "segment_thick_share", "segment_thin_share",
                            "segment_no_hit_share", "referrals_approved", "referrals_rejected"}
    assert summary["events"] == 3000 and summary["shadow_version"] == "8" and summary["reviewed"] == 2
    # The two referral reviews are not overrides; the one real override reversed an automated rejection (low side).
    assert summary["referrals_approved"] == 1 and summary["referrals_rejected"] == 1
    assert summary["low_side_overrides"] == 1 and summary["high_side_overrides"] == 0
    bins_rows = writer.tables["model_stability_bins_daily"]
    assert len(bins_rows) == SCORE_SPEC["n_bins"] and written["model_stability_bins_daily"] == len(bins_rows)
    assert sum(r["actual_pct"] for r in bins_rows) == pytest.approx(100.0)
    assert sum(r["index_value"] for r in bins_rows) == pytest.approx(summary["score_psi"], rel=1e-6)
    assert bins_rows[0]["score_range"].startswith("<=") and bins_rows[-1]["score_range"].startswith(">")
    assert "sk_id_curr" not in json.dumps(writer.tables)


def test_thin_window_still_publishes_a_summary_without_bins():
    writer = FakeWriter()
    publish.publish(build(rng.beta(2, 20, 20)), SCORE_SPEC, writer)
    assert writer.tables["model_monitoring_summary_daily"][0]["score_psi"] is None
    assert not writer.tables.get("model_stability_bins_daily")


class Response:
    status = 200

    def read(self, n=-1):
        return b""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Conn:
    sent = []

    def __init__(self, host, port=None, timeout=None):
        pass

    def request(self, method, path, body=None, headers=None):
        Conn.sent.append((method, path, body, headers))

    def getresponse(self):
        return Response()

    def close(self):
        pass


def test_writer_posts_json_rows_with_basic_auth_and_never_prints_the_password():
    w = clickhouse_writer.ClickHouseWriter("http://ch:8123", "model_monitoring_writer", "pw", connection_factory=Conn)
    assert w.insert("model_dev_gains", [{"model_version": "7", "decile": 1}]) == 1
    method, path, body, headers = Conn.sent[-1]
    assert method == "POST" and "INSERT%20INTO%20model_monitoring.model_dev_gains%20FORMAT%20JSONEachRow" in path
    assert json.loads(body) == {"model_version": "7", "decile": 1}
    assert headers["Authorization"].startswith("Basic ") and "pw" not in path
    with pytest.raises(ValueError):
        w.insert("x; DROP TABLE y", [{"a": 1}])
