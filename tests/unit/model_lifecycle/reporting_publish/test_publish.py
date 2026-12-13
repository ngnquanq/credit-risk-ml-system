import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from reporting_publish import holdout, main as job, registry
from validation import bins

rng = np.random.default_rng(11)


def test_gains_are_cumulative_riskiest_first_and_hold_no_rows():
    n = 5000
    p = rng.beta(2, 8, n)
    y = (rng.random(n) < p).astype(int)
    rows = holdout.gains_rows(y, p, "7")
    assert [r["decile"] for r in rows] == list(range(1, 11))
    assert sum(r["applications"] for r in rows) == n and sum(r["bads"] for r in rows) == y.sum()
    assert rows[-1]["cum_bad_pct"] == pytest.approx(100.0) and rows[-1]["cum_good_pct"] == pytest.approx(100.0)
    assert rows[0]["bad_rate"] > rows[-1]["bad_rate"]
    assert rows[0]["cum_bad_pct"] > rows[0]["cum_good_pct"]
    assert set(rows[0]) == {"model_version", "decile", "applications", "bads", "bad_rate", "cum_bad_pct", "cum_good_pct"}


def test_gains_need_both_classes_and_enough_rows():
    with pytest.raises(ValueError):
        holdout.gains_rows([0] * 20, [0.1] * 20, "7")
    with pytest.raises(ValueError):
        holdout.gains_rows([0, 1], [0.1, 0.2], "7")


def test_summary_matches_validation_metrics_and_bin_edges_follow_score_bins():
    p = rng.beta(2, 8, 4000)
    y = (rng.random(4000) < p).astype(int)
    s = holdout.summary_row(y, p, "7", "holdout")
    assert s["gini"] == pytest.approx(2 * s["auc"] - 1) and 0.5 < s["auc"] < 1 and s["population"] == "holdout"
    spec = bins.score_bins(p)
    edges = holdout.bin_edge_rows(spec, "7")
    assert len(edges) == spec["n_bins"] and edges[0]["lower"] is None and edges[-1]["upper"] is None
    assert edges[1]["lower"] == edges[0]["upper"]


def test_sign_offs_from_tags_missing_is_open():
    tags = {"signoff.development": "approved@2026-11-30T10:00:00Z", "signoff.model_validation": "rejected",
            "signoff.risk_management": "garbage"}
    rows = {r["stage"]: r for r in registry.sign_off_rows("7", tags)}
    assert list(rows) == list(registry.STAGES)
    assert rows["development"]["status"] == "approved" and rows["development"]["signed_at"] == "2026-11-30 10:00:00"
    assert rows["model_validation"]["status"] == "rejected" and rows["model_validation"]["signed_at"] is None
    assert rows["risk_management"]["status"] == "open" and rows["post_implementation_review"]["status"] == "open"


class FakeClient:
    def __init__(self, tags=None, same=False):
        self.mv = {"champion": SimpleNamespace(version="7", run_id="r7", tags=tags or {}, last_updated_timestamp=1_764_500_000_000),
                   "challenger": SimpleNamespace(version="7" if same else "8", run_id="r8", tags={}, last_updated_timestamp=None)}
        self.downloaded = []

    def get_model_version_by_alias(self, name, alias):
        return self.mv[alias]

    def get_run(self, run_id):
        return SimpleNamespace(data=SimpleNamespace(metrics={"val_auc": 0.77, "val_gini": 0.54, "val_ks": 0.4}, tags={"feature_set_sha256": "abc"}))

    def download_artifacts(self, run_id, artifact, dest):
        self.downloaded.append((run_id, artifact))
        raise FileNotFoundError(artifact)


class FakeWriter:
    def __init__(self):
        self.tables = {}

    def insert(self, table, rows):
        self.tables.setdefault(table, []).extend(rows)
        return len(rows)


def args(parts):
    return job.build_parser().parse_args(["--parts", parts])


def test_registry_parts_publish_champion_and_challenger():
    w = FakeWriter()
    result = job.run(args("versions,sign_offs,thresholds"), writer=w, client=FakeClient({"validation.approved": "true", "validation.approved_by": "risk-owner",
                                                                                         "validation.approved_at": "2026-11-29T09:00:00Z"}))
    assert not result["failed"]
    versions = {r["model_version"]: r for r in w.tables["model_versions"]}
    assert versions["7"]["alias"] == "champion" and versions["8"]["alias"] == "challenger"
    assert versions["7"]["auc"] == 0.77 and versions["7"]["feature_set_sha256"] == "abc"
    assert versions["7"]["validated_by"] == "risk-owner" and versions["7"]["validated_at"] == "2026-11-29 09:00:00"
    assert versions["8"]["validated_by"] is None and versions["7"]["parity_gap"] is None
    assert len(w.tables["sign_offs"]) == 8 and len(w.tables["reporting_thresholds"]) == 4


def test_version_holding_both_aliases_is_listed_once_as_champion():
    w = FakeWriter()
    job.run(args("versions"), writer=w, client=FakeClient(same=True))
    assert [(r["model_version"], r["alias"]) for r in w.tables["model_versions"]] == [("7", "champion")]


def test_gains_without_a_bundle_fails_that_part_only():
    w = FakeWriter()
    result = job.run(args("thresholds,gains"), writer=w, client=FakeClient())
    assert "gains" in result["failed"] and "thresholds" in result["written"]
    assert "reporting_thresholds" in w.tables


def test_dry_run_writes_nothing():
    w = FakeWriter()
    ns = job.build_parser().parse_args(["--parts", "thresholds", "--dry-run"])
    assert job.run(ns, writer=w)["written"] == {"thresholds": {"reporting_thresholds": 4}}
    assert not w.tables


def test_holdout_scoring_uses_the_frozen_preprocessing_and_never_refits(tmp_path):
    """The job scores with preprocess.json and the saved booster; a fake booster stands in for xgboost."""
    from preprocessing import fit

    train = pd.DataFrame({"A": rng.normal(size=500), "B": rng.normal(size=500)})
    params = fit(train, {"num_other": ["A", "B"]})
    bundle = holdout.Bundle.__new__(holdout.Bundle)
    bundle.params, bundle.order, bundle.score_bins, bundle.root = params, params["feature_order"], {}, tmp_path

    class Booster:
        def inplace_predict(self, matrix):
            return 1 / (1 + np.exp(-matrix[:, 0]))

    bundle._booster = Booster()
    before = json.dumps(params, sort_keys=True)
    frame = pd.DataFrame({"A": rng.normal(size=400), "B": rng.normal(size=400), "SK_ID_CURR": range(400)})
    frame["TARGET"] = (rng.random(400) < 0.2).astype(int)
    path = tmp_path / "holdout.parquet"
    frame.to_parquet(path)
    out = holdout.score_population(bundle, path, "7", "holdout")
    assert json.dumps(params, sort_keys=True) == before
    assert out["model_dev_summary"][0]["applications"] == 400 and len(out["model_dev_gains"]) == 10
    assert "SK_ID_CURR" not in json.dumps(out)
    with pytest.raises(ValueError):
        holdout.score_population(bundle, _write(tmp_path, frame[["A", "TARGET"]]), "7", "holdout")


def _write(tmp_path, frame):
    path = tmp_path / "bad.parquet"
    frame.to_parquet(path)
    return path


def test_current_dashboard_assignments_track_route_through_rejection_promotion_and_rollback(tmp_path, monkeypatch):
    import sqlite3
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[4] / "platform/analytics/superset"))
    from crs_bi.contract import DATASETS, REPORTING_ENVIRONMENT
    from crs_bi.dashboards.governance import CARDS

    client = FakeClient()
    old, candidate = client.mv.values()
    old.tags = {"signoff.development": "approved"}
    candidate.tags = {"signoff.development": "rejected"}
    original_download = client.download_artifacts

    def download(run_id, artifact, dest):
        if run_id == "r8" and artifact == "serving":
            path = Path(dest) / "serving"
            path.mkdir()
            (path / "feast_metadata.yaml").write_text("{}")
            return str(path)
        return original_download(run_id, artifact, dest)

    client.download_artifacts = download
    client.get_model_version = lambda name, version: {"7": old, "8": candidate}[version]
    ns = job.build_parser().parse_args([
        "--parts", "versions,sign_offs", "--routing-file", str(tmp_path / "routing.json"),
        "--environment", REPORTING_ENVIRONMENT,
    ])
    db = sqlite3.connect(":memory:")
    db.executescript("""
        ATTACH DATABASE ':memory:' AS model_monitoring;
        CREATE TABLE model_monitoring.model_role_assignments (
            environment, role, model_version, activated_at, PRIMARY KEY (environment, role));
        CREATE TABLE model_monitoring.model_versions (
            model_version PRIMARY KEY, alias, auc, gini, ks, feature_set_name, feature_set_sha256, validated_by,
            validated_at, parity_gap, validation_evidence);
        CREATE TABLE model_monitoring.sign_offs (
            model_version, stage, status, signed_at, PRIMARY KEY (model_version, stage));
        INSERT INTO model_monitoring.model_versions (model_version, alias) VALUES ('99', 'champion');
        INSERT INTO model_monitoring.sign_offs VALUES ('99', 'development', 'approved', NULL);
        INSERT INTO model_monitoring.model_role_assignments VALUES ('elsewhere', 'champion', '99', '2026-12-13');
    """)

    def current_rows(dataset):
        # SQLite exercises the dashboard SQL against rows after ClickHouse's FINAL deduplication.
        sql = DATASETS[dataset].virtual_sql.replace(" FINAL", "")
        return db.execute(sql).fetchall()

    def publish(route, requested, at, previous=None):
        def lookup(name, alias):
            if alias == "champion":
                return {"7": old, "8": candidate}[requested]
            raise RuntimeError("alias not found")

        client.get_model_version_by_alias = lookup
        Path(ns.routing_file).write_text(json.dumps({
            "champion": route, "champion_activated_at": at, "previous": previous,
            "updated_at": "2026-12-13T12:00:00Z",
        }))
        writer = FakeWriter()
        result = job.run(ns, writer=writer, client=client)
        assert not result["failed"]
        for table in ("model_role_assignments", "sign_offs", "model_versions"):
            for row in writer.tables[table]:
                columns = [key for key in row if key not in {"generated_at", "promoted_at"}]
                params = ",".join("?" for _ in columns)
                db.execute(f"INSERT OR REPLACE INTO model_monitoring.{table} ({','.join(columns)}) VALUES ({params})",
                           [row[key] for key in columns])

    for active, requested, day, previous in [
        ("7", "8", "01", None),  # Rejected request remains visible only as a requested assignment.
        ("8", "8", "02", "7"),   # The old champion loses its requested alias.
        ("7", "7", "03", "8"),   # Rollback records a new activation for the previous champion.
    ]:
        publish(active, requested, f"2026-12-{day}T00:00:00Z", previous)
        assert current_rows("active_champion") == [(active, f"2026-12-{day} 00:00:00")]
        assert {row[0] for row in current_rows("sign_offs")} == {active}
        versions = {row[0]: row for row in current_rows("model_versions")}
        assert {version for version, row in versions.items() if row[-2]} == {requested}
        assert versions["99"][-3] is None
        assert {row[0] for row in current_rows("model_versions")} == {"7", "8", "99"}

    assert CARDS[0].dataset == "active_champion"
    assert CARDS[2].dataset == "sign_offs"
    assert "status = 'approved'" in CARDS[2].params["metrics"][0]["sqlExpression"]


def test_historical_kfp_evidence_is_flagged_and_excluded_from_policy_analysis(tmp_path):
    client = FakeClient({"validation.approved": "true", "validation.approved_by": "test reviewer"})
    data = client.get_run("r7").data
    data.metrics["auc_ci_lower"] = 0.73
    client.get_run = lambda _: SimpleNamespace(data=data)
    route = tmp_path / "routing.json"
    route.write_text('{"champion": "7"}')
    writer = FakeWriter()
    ns = job.build_parser().parse_args(["--parts", "versions,strategy", "--routing-file", str(route)])
    outcome = job.run(ns, writer=writer, client=client)
    history = next(row for row in writer.tables["model_versions"] if row["model_version"] == "7")
    assert history["validation_evidence"] == "tuning_exposed"
    assert history["validated_by"] is None
    assert "tuning-exposed" in outcome["failed"]["strategy"]


def test_read_routing_treats_a_null_champion_as_unrouted(tmp_path):
    path = tmp_path / "routing.json"
    path.write_text(json.dumps({"model": "credit_risk", "champion": None}))
    assert job.read_routing(str(path)) == {}
    path.write_text(json.dumps({"model": "credit_risk"}))
    with pytest.raises(ValueError):
        job.read_routing(str(path))
    assert job.read_routing(str(tmp_path / "absent.json")) == {}
