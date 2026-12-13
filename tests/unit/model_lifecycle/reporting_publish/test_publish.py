import json
import sqlite3
from pathlib import Path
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

    def get_registered_model(self, name):
        return SimpleNamespace(aliases={alias: mv.version for alias, mv in self.mv.items()})

    def get_model_version(self, name, version):
        return next(mv for mv in self.mv.values() if mv.version == version)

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
    job.run(args("versions,sign_offs"), writer=w, client=FakeClient(same=True))
    assert [(r["model_version"], r["alias"]) for r in w.tables["model_versions"]] == [("7", "champion")]
    assert [(r["alias"], r["model_version"]) for r in w.tables["model_alias_assignments"]] == [
        ("champion", "7"), ("challenger", "7"),
    ]


def test_governance_follows_a_reassigned_champion_and_its_signoffs(monkeypatch):
    root = Path(__file__).resolve().parents[4]
    monkeypatch.syspath_prepend(str(root / "platform/analytics/superset"))
    from crs_bi.contract import DATASETS
    from crs_bi.dashboards.governance import DASHBOARD

    class CountIf:
        def __init__(self):
            self.count = 0

        def step(self, condition):
            self.count += bool(condition)

        def finalize(self):
            return self.count

    class MaxIf:
        def __init__(self):
            self.value = ""

        def step(self, value, condition):
            if condition:
                self.value = max(self.value, value)

        def finalize(self):
            return self.value

    class LocalWriter(FakeWriter):
        def insert(self, table, rows):
            count = super().insert(table, rows)
            if rows:
                keys = ", ".join(rows[0])
                binds = ", ".join(f":{key}" for key in rows[0])
                db.executemany(f"INSERT OR REPLACE INTO model_monitoring.{table} ({keys}) VALUES ({binds})", rows)
            return count

    with sqlite3.connect(":memory:") as db:
        db.execute("ATTACH DATABASE ':memory:' AS model_monitoring")
        version_columns = ", ".join(DATASETS["model_versions"].column_names)
        db.executescript(f"""
            CREATE TABLE model_monitoring.model_versions ({version_columns}, PRIMARY KEY (model_version));
            CREATE TABLE model_monitoring.sign_offs
                (model_version, stage, status, signed_at, PRIMARY KEY (model_version, stage));
            CREATE TABLE model_monitoring.model_alias_assignments
                (model_name, alias, model_version, observed_at, PRIMARY KEY (model_name, alias));
        """)
        db.create_aggregate("countIf", 1, CountIf)
        db.create_aggregate("maxIf", 2, MaxIf)
        charts = {chart.key: chart for chart in DASHBOARD.charts()}

        def metrics(chart_key, labels):
            chart = charts[chart_key]
            sql = DATASETS[chart.dataset].virtual_sql.replace(" FINAL", "")
            expressions = ", ".join(m["sqlExpression"] for m in chart.params["metrics"] if m["label"] in labels)
            return db.execute(f"SELECT {expressions} FROM ({sql})").fetchone()

        client = FakeClient(tags={f"signoff.{stage}": "approved" for stage in registry.STAGES})
        writer = LocalWriter()
        ns = job.build_parser().parse_args(["--parts", "versions,sign_offs", "--model-name", "credit_risk_model"])
        assert not job.run(ns, writer=writer, client=client)["failed"]
        assert metrics("kpi_champion", {"version"}) == ("7",)
        assert metrics("kpi_signoffs", {"open", "rejected", "approved"}) == (0, 0, 4)

        client.mv["champion"] = client.mv.pop("challenger")
        client.mv["champion"].tags = {"signoff.development": "approved", "signoff.model_validation": "rejected"}
        assert not job.run(ns, writer=writer, client=client)["failed"]
        db.execute("INSERT INTO model_monitoring.model_alias_assignments VALUES ('another_model', 'champion', '7', '')")
        assert db.execute("SELECT alias FROM model_monitoring.model_versions WHERE model_version = '7'").fetchone() == ("champion",)
        assert metrics("kpi_champion", {"version"}) == ("8",)
        assert metrics("kpi_signoffs", {"open", "rejected", "approved"}) == (2, 1, 1)
        version_query = DATASETS["model_versions"].virtual_sql.replace(" FINAL", "")
        assert db.execute(f"SELECT model_version, alias FROM ({version_query}) ORDER BY model_version").fetchall() == [
            ("7", ""), ("8", "champion"),
        ]
        signoff_query = DATASETS["sign_offs"].virtual_sql.replace(" FINAL", "")
        assert db.execute(f"SELECT DISTINCT model_version FROM ({signoff_query})").fetchall() == [("8",)]
        styling = charts["signoffs"].params["conditional_formatting"]
        assert {rule["targetValue"] for rule in styling} == {"open", "rejected"}
        assert len({rule["colorScheme"] for rule in styling}) == 2

        del client.mv["champion"]
        assert not job.run(ns, writer=writer, client=client)["failed"]
        assert metrics("kpi_champion", {"version"}) == ("",)
        assert db.execute(signoff_query).fetchall() == []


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
