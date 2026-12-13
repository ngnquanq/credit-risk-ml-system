import io
import json

import numpy as np
import pandas as pd
import pytest

from monitoring import bundles, events, inputs, main as job, prometheus, publish, report as rep
from validation import bins

rng = np.random.default_rng(7)
N_REF = 20_000
REF = pd.DataFrame({
    "AMT": rng.lognormal(10, 0.5, N_REF),
    "AGE": rng.normal(40, 10, N_REF),
    "KIND": rng.choice(["a", "b", "c"], N_REF, p=[0.6, 0.3, 0.1]),
})
REF.loc[rng.choice(N_REF, 1000, replace=False), "AGE"] = np.nan
REF_SCORES = rng.beta(2, 20, N_REF)
SCORE_SPEC = bins.score_bins(REF_SCORES)
FEATURE_SPEC = bins.feature_bins(REF, ["AMT", "AGE", "KIND"], categorical=["KIND"])


def make_events(scores, version="7", shadow_scores=None, unavailable=0):
    out = []
    for i, p in enumerate(scores):
        band = "APPROVE" if p < 0.25 else ("REJECT" if p > 0.35 else "UNDER_REVIEW")
        e = {"event_id": f"e{version}-{i}", "sk_id_curr": str(i), "band": band, "probability": float(p), "model_version": version,
             "status": {"APPROVE": "approved", "REJECT": "rejected", "UNDER_REVIEW": "manual_review"}[band], "reasons": ["score_band"]}
        if shadow_scores is not None:
            e["shadow"] = {"version": "8", "probability": float(shadow_scores[i]), "band": band}
        out.append(e)
    for j in range(unavailable):
        out.append({"event_id": f"u{j}", "sk_id_curr": f"u{j}", "band": "UNDER_REVIEW", "status": "manual_review",
                    "reasons": ["feature_data_unavailable"], "model_version": version})
    return out


def run_report(raw, reader=None, feature_spec=FEATURE_SPEC, **kw):
    parsed, dups = events.dedupe(events.parse_event(r) for r in raw)
    return rep.build_report(parsed, model_version="7", score_spec=SCORE_SPEC, feature_spec=feature_spec,
                            reader=reader, duplicates_dropped=dups, **kw)


def test_same_distribution_is_stable_and_decision_mix_is_reported():
    scores = rng.beta(2, 20, 5000)
    r = run_report(make_events(scores, unavailable=50))
    assert r["score_psi"]["status"] == "stable" and r["score_psi"]["psi"] < 0.05
    d = r["decisions"]
    assert d["events"] == 5050 and d["scored"] == 5000
    assert d["unavailable_rate"] == pytest.approx(50 / 5050)
    assert d["approval_rate"] + d["reject_rate"] + d["manual_review_rate"] == pytest.approx(1.0)
    assert d["unavailable_reasons"] == {"feature_data_unavailable": 50}
    assert d["mean_probability"] == pytest.approx(scores.mean())


def test_shifted_scores_are_flagged_and_other_versions_are_not_scored():
    r = run_report(make_events(rng.beta(4, 12, 4000)) + make_events(rng.beta(2, 20, 30), version="6"))
    assert r["score_psi"]["status"] == "shift"
    assert r["events"]["other_versions"] == {"6": 30} and r["events"]["champion"] == 4000


def test_duplicates_are_dropped_and_small_samples_are_not_judged():
    raw = make_events(rng.beta(2, 20, 20))
    r = run_report(raw + raw)
    assert r["events"]["duplicates_dropped"] == 20 and r["events"]["champion"] == 20
    assert r["score_psi"]["status"] == "insufficient_data" and r["overall_status"] == "insufficient_data"


def test_shadow_psi_and_agreement():
    scores = rng.beta(2, 20, 3000)
    same = run_report(make_events(scores, shadow_scores=scores))
    assert same["shadow"]["psi"] == 0.0 and same["shadow"]["band_agreement_rate"] == 1.0
    worse = run_report(make_events(scores, shadow_scores=np.clip(scores * 2, 0, 1)))
    assert worse["shadow"]["status"] == "shift" and worse["shadow"]["versions"] == ["8"]
    assert run_report(make_events(scores))["shadow"]["status"] == "no_shadow"


def test_shadow_swap_set_matrix_and_prometheus_exposition():
    raw = []
    # 60 APPROVE->APPROVE, 25 REJECT->APPROVE (high-risk swap), 15 APPROVE->REJECT, 20 UNDER_REVIEW->UNDER_REVIEW = 120 paired
    specs = [
        ("APPROVE", 0.10, "APPROVE", 0.12, 60),
        ("REJECT", 0.45, "APPROVE", 0.18, 25),
        ("APPROVE", 0.15, "REJECT", 0.42, 15),
        ("UNDER_REVIEW", 0.30, "UNDER_REVIEW", 0.31, 20),
    ]
    idx = 0
    for c_band, c_prob, s_band, s_prob, count in specs:
        for _ in range(count):
            raw.append({
                "event_id": f"sw-{idx}",
                "sk_id_curr": str(idx),
                "band": c_band,
                "probability": c_prob,
                "model_version": "7",
                "status": {"APPROVE": "approved", "REJECT": "rejected", "UNDER_REVIEW": "manual_review"}[c_band],
                "reasons": ["score_band"],
                "shadow": {"version": "8", "probability": s_prob, "band": s_band},
            })
            idx += 1
    rep_out = run_report(raw)
    sh = rep_out["shadow"]
    assert sh["compared"] == 120
    assert sh["band_agreement_rate"] == pytest.approx(80 / 120)
    assert sh["reject_to_approve"] == 25
    assert sh["reject_to_approve_rate"] == pytest.approx(25 / 120)
    assert sh["approve_to_reject"] == 15
    assert sh["approve_to_reject_rate"] == pytest.approx(15 / 120)
    assert sh["swap_set"]["REJECT"]["APPROVE"] == 25
    assert sh["swap_set"]["APPROVE"]["REJECT"] == 15
    assert sh["swap_set"]["UNDER_REVIEW"]["UNDER_REVIEW"] == 20

    text = prometheus.render(rep_out)
    assert 'model_monitoring_shadow_swap_events{model_version="7",champion_band="REJECT",shadow_band="APPROVE"} 25' in text
    assert 'model_monitoring_shadow_swap_events{model_version="7",champion_band="APPROVE",shadow_band="REJECT"} 15' in text


def live_inputs(n, shift_amt=1.0, missing_age=0.05):
    frame = pd.DataFrame({
        "SK_ID_CURR": [str(i) for i in range(n)],
        "AMT": rng.lognormal(10, 0.5, n) * shift_amt,
        "AGE": rng.normal(40, 10, n),
        "KIND": rng.choice(["a", "b", "c"], n, p=[0.6, 0.3, 0.1]),
    })
    frame.loc[rng.random(n) < missing_age, "AGE"] = np.nan
    return frame


def test_csi_ranks_the_drifted_input_first_and_reports_missing_rates():
    n = 4000
    raw = make_events(rng.beta(2, 20, n))
    r = run_report(raw, reader=inputs.InMemoryInputReader(live_inputs(n, shift_amt=1.6)))
    ranked = r["csi"]["ranked"]
    assert ranked[0]["feature"] == "AMT" and ranked[0]["status"] == "shift"
    assert [x["status"] for x in ranked[1:]] == ["stable", "stable"]
    assert r["overall_status"] == "shift"
    assert r["csi"]["mean_missing_rate"] == pytest.approx(0.05 / 3, abs=0.01)


def test_csi_sees_a_jump_in_missing_values():
    n = 4000
    r = run_report(make_events(rng.beta(2, 20, n)), reader=inputs.InMemoryInputReader(live_inputs(n, missing_age=0.5)))
    top = r["csi"]["ranked"][0]
    assert top["feature"] == "AGE" and top["status"] == "shift"
    assert top["missing_rate"] == pytest.approx(0.5, abs=0.03) and top["expected_missing_rate"] == pytest.approx(0.05)


def test_input_quality_reports_invalid_numeric_values_ranges_and_new_categories():
    scores = rng.beta(2, 20, 200)
    raw = make_events(scores)
    frame = live_inputs(len(raw)).astype({"AMT": "object"})
    frame.loc[:9, "AMT"] = "not-a-number"
    frame.loc[10:19, "AMT"] = float(REF["AMT"].max()) * 5
    frame.loc[:9, "KIND"] = "new-category"
    result = run_report(raw, reader=inputs.InMemoryInputReader(frame))
    quality = result["input_quality"]
    assert quality["status"] == "investigate"
    assert quality["features"]["AMT"]["invalid_type"] == 10
    assert quality["features"]["AMT"]["out_of_range"] >= 10
    assert quality["features"]["KIND"]["unseen_category"] == 10
    assert result["overall_status"] in {"investigate", "shift"}


def test_override_report_is_version_scoped_and_separates_unscored_reviews():
    rows = [
        {"model_version": "7", "score": 0.3, "outcome": "approved"},
        {"model_version": "7", "score": 0.4, "outcome": "rejected"},
        {"model_version": "7", "score": None, "outcome": "approved"},
        {"model_version": "6", "score": 0.2, "outcome": "rejected"},
        {"model_version": None, "score": 0.2, "outcome": "approved"},
    ]
    result = run_report(make_events(rng.beta(2, 20, 100)), override_rows=rows)["overrides"]
    assert result["events"] == 3 and result["attributed"] == 2
    assert result["unscored"] == 1 and result["unattributable"] == 1
    assert result["other_versions"] == {"6": 1}
    assert result["by_direction"] == {"toward_approval": 1, "toward_rejection": 1}
    assert result["direction_rate"]["toward_approval"] == pytest.approx(0.5)


def test_postgres_override_reader_uses_original_automated_row_and_no_ids():
    class FakeCursor:
        description = [("outcome",), ("model_version",), ("score",), ("kind",)]

        def __init__(self):
            self.sql = ""
            self.params = None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def execute(self, sql, params):
            self.sql, self.params = sql, params

        def fetchall(self):
            return [("approved", "7", 0.22, "referral")]

    class FakeConnection:
        def __init__(self):
            self.cursor_value = FakeCursor()

        def cursor(self):
            return self.cursor_value

    from datetime import datetime, timezone

    conn = FakeConnection()
    rows = inputs.PostgresOverrideReader(conn).read(datetime(2025, 1, 1, tzinfo=timezone.utc),
                                                     datetime(2025, 1, 2, tzinfo=timezone.utc))
    assert rows == [{"outcome": "approved", "model_version": "7", "score": 0.22, "kind": "referral"}]
    assert "automated_decision IS TRUE" in conn.cursor_value.sql
    assert "ORDER BY sk_id_curr, id ASC" in conn.cursor_value.sql
    assert "kind' = 'override'" in conn.cursor_value.sql  # real overrides are read apart from referral reviews
    assert "from_status" in conn.cursor_value.sql and "LIMIT" not in conn.cursor_value.sql
    assert "sk_id_curr" not in rows[0] and "reviewer" not in rows[0]
    assert len(conn.cursor_value.params) == 2


def test_real_overrides_are_counted_against_automated_decisions_not_referrals():
    scores = np.concatenate([np.full(40, 0.1), np.full(30, 0.5), np.full(10, 0.3)])  # 40 approved, 30 rejected, 10 referred
    rows = [{"model_version": "7", "score": 0.3, "outcome": "approved"}] * 4 + [  # reviews of referrals
        {"model_version": "7", "score": 0.5, "outcome": "approved", "kind": "override"},  # automated rejection reversed
        {"model_version": "7", "score": 0.1, "outcome": "rejected", "kind": "override"}] * 1
    rows += [{"model_version": "7", "score": 0.5, "outcome": "approved", "kind": "override"}]
    result = run_report(make_events(scores), override_rows=rows)["overrides"]
    assert result["attributed"] == 4 and result["by_direction"]["toward_approval"] == 4  # referrals only
    assert result["overrides"]["low_side"] == 2 and result["overrides"]["high_side"] == 1
    assert (result["automated_rejected"], result["automated_approved"]) == (30, 40)
    assert result["overrides"]["low_side_rate"] == pytest.approx(2 / 30)
    assert result["overrides"]["high_side_rate"] == pytest.approx(1 / 40)
    text = prometheus.render(run_report(make_events(scores), override_rows=rows))
    assert 'model_monitoring_override_direction{model_version="7",direction="low_side"} 2' in text
    assert 'model_monitoring_automated_decisions{model_version="7",outcome="rejected"} 30' in text
    nothing = run_report(make_events(scores), override_rows=[{"model_version": "7", "score": 0.3, "outcome": "approved"}] * 5)
    assert nothing["overrides"]["overrides"]["low_side"] == 0  # referral reviews alone are never overrides


def test_shadow_agreement_and_psi_use_only_events_both_models_scored():
    scores = rng.beta(2, 20, 600)
    raw = make_events(scores, shadow_scores=scores)
    for i in range(400):  # referrals the champion did not score: a rule band against a shadow score band
        raw.append({"event_id": f"r{i}", "sk_id_curr": f"r{i}", "band": "UNDER_REVIEW", "status": "manual_review",
                    "reasons": ["thin_file"], "model_version": "7",
                    "shadow": {"version": "8", "probability": 0.1, "band": "APPROVE"}})
    for i in range(50):  # shadow failed
        raw.append({"event_id": f"x{i}", "sk_id_curr": f"x{i}", "band": "APPROVE", "status": "approved", "probability": 0.1,
                    "model_version": "7", "shadow": {"version": "8", "error": "shadow_error", "band": "REJECT"}})
    shadow = run_report(raw)["shadow"]
    assert shadow["band_agreement_rate"] == 1.0 and shadow["compared"] == 600
    assert shadow["psi"] == 0.0


def test_csi_comes_from_decision_time_bin_codes_when_the_warehouse_holds_nobody():
    n = 400
    size = {name: len(spec["expected_share"]) for name, spec in FEATURE_SPEC["features"].items()}
    raw = make_events(rng.beta(2, 20, n))
    for i, e in enumerate(raw):  # every applicant in the first bin of every input: a clear shift
        e["feature_bin_codes"] = {name: 0 for name in size}
    empty_warehouse = inputs.InMemoryInputReader(pd.DataFrame({"SK_ID_CURR": []}))
    r = run_report(raw, reader=empty_warehouse)
    assert r["csi"]["source"] == "decision_bin_codes" and r["csi"]["rows"] == n
    assert len(r["csi"]["ranked"]) == len(size) and r["csi"]["status"] == "shift"
    rows = publish.feature_rows(r)
    assert len(rows) == len(size) and "sk_id_curr" not in json.dumps(rows)
    few = run_report(raw[:10], reader=empty_warehouse, min_events=100)
    assert few["csi"]["status"] != "shift" and few["csi"].get("source") != "decision_bin_codes"
    assert events.parse_event({"feature_bin_codes": {"A": 2, "B": "x", "C": True, "D": -1}}).feature_bin_codes == {"A": 2}


def test_csi_lists_inputs_the_reader_cannot_supply():
    n = 500
    reader = inputs.InMemoryInputReader(live_inputs(n).drop(columns=["AGE"]))
    r = run_report(make_events(rng.beta(2, 20, n)), reader=reader)
    assert r["csi"]["unavailable_features"] == ["AGE"] and len(r["csi"]["ranked"]) == 2
    assert run_report(make_events(rng.beta(2, 20, n)), reader=None)["csi"]["status"] == "no_reader"
    assert run_report(make_events(rng.beta(2, 20, n)), feature_spec=None)["csi"]["status"] == "no_baseline"


def test_jsonl_source_skips_bad_lines():
    src = events.JsonlEventSource(io.StringIO('{"a": 1}\n\nnot json\n[1]\n{"b": 2}\n'))
    assert list(src.read()) == [{"a": 1}, {"b": 2}] and src.skipped == 2
    assert src.line_count == 5


def test_event_without_valid_probability_has_no_score_and_score_falls_back():
    assert events.parse_event({"probability": 1.7}).probability is None
    assert events.parse_event({"score": 0.3}).probability == 0.3
    assert events.parse_event({"shadow": {"version": 8, "error": "shadow_error"}}).shadow.error == "shadow_error"


def test_prometheus_text_has_gauges_with_labels():
    n = 2000
    r = run_report(make_events(rng.beta(2, 20, n)), reader=inputs.InMemoryInputReader(live_inputs(n)))
    text = prometheus.render(r)
    assert '# TYPE model_monitoring_score_psi gauge' in text
    assert 'model_monitoring_score_psi_events{model_version="7"} 2000' in text
    assert 'model_monitoring_csi{model_version="7",feature="AMT"}' in text
    assert 'model_monitoring_status{model_version="7",kind="overall"}' in text
    assert 'model_monitoring_input_missing_rate{model_version="7",feature="AGE"}' in text
    assert "model_monitoring_override_direction" not in text  # no review reader was configured
    assert "nan" not in text.lower()


def test_prometheus_exposes_review_direction_only_when_reader_is_available():
    raw = make_events(rng.beta(2, 20, 100))
    report = run_report(raw, override_rows=[
        {"model_version": "7", "score": 0.3, "outcome": "approved"},
        {"model_version": "7", "score": 0.4, "outcome": "rejected"},
    ])
    text = prometheus.render(report)
    assert 'model_monitoring_referral_outcome{model_version="7",outcome="approved"} 1' in text
    assert 'model_monitoring_referral_outcome{model_version="7",outcome="rejected"} 1' in text
    assert text.count("# TYPE model_monitoring_referral_outcome gauge") == 1
    assert "model_monitoring_referral_review_unscored" in text


class FakeClickHouse:
    def __init__(self):
        self.queries = []

    def query_df(self, sql, parameters=None):
        self.queries.append((sql, parameters))
        if "system.columns" in sql:
            return pd.DataFrame({"table": ["mart_application", "mart_application", "mart_bureau_features"],
                                 "name": ["SK_ID_CURR", "amt", "SK_ID_CURR"]})
        return pd.DataFrame({"SK_ID_CURR": [1, 2], "amt": [10.0, 20.0]})


def test_clickhouse_reader_selects_only_known_columns_with_bound_ids():
    client = FakeClickHouse()
    out = inputs.ClickHouseInputReader(client).read(["1", "2", "x"], ["AMT", "AGE"])
    assert list(out.columns) == ["AMT"] and len(out) == 2
    sql, params = client.queries[-1]
    assert "application_mart" in sql and params == {"ids": [1, 2]} and "1, 2" not in sql


def test_job_end_to_end_with_fakes_writes_report_prom_and_log(tmp_path, capsys):
    n = 1000
    for version in ("7",):
        d = tmp_path / "bundles" / version
        d.mkdir(parents=True)
        (d / "score_bins.json").write_text(json.dumps(SCORE_SPEC))
        (d / "feature_bins.json").write_text(json.dumps(FEATURE_SPEC))
    from serving_bundle import SCORING_FILES, sha256_bytes

    for name in SCORING_FILES:
        (d / name).write_text("{}")
    manifest = json.dumps({"files": {path.name: sha256_bytes(path.read_bytes()) for path in d.iterdir()}}).encode()
    (d / "manifest.json").write_bytes(manifest)
    routing = tmp_path / "routing.json"
    routing.write_text(json.dumps({"champion": "7", "manifests": {"7": sha256_bytes(manifest)}}))
    args = job.build_parser().parse_args([
        "--events-file", "-", "--routing-file", str(routing), "--bundle-dir", str(tmp_path / "bundles"),
        "--report-out", str(tmp_path / "out" / "r.json"), "--prom-file", str(tmp_path / "out" / "m.prom"),
    ])
    from observability import configure_logging
    configure_logging(service="model-monitoring", component="monitoring")
    result = job.run(args, reader=inputs.InMemoryInputReader(live_inputs(n)), raw_events=iter(make_events(rng.beta(2, 20, n))))
    assert result["overall_status"] == "stable"
    assert json.loads((tmp_path / "out" / "r.json").read_text())["model_version"] == "7"
    assert "model_monitoring_score_psi" in (tmp_path / "out" / "m.prom").read_text()
    logged = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    event = next(x for x in logged if x["event"] == "model.monitoring")
    assert event["model_version"] == "7" and event["fields"]["overall_status"] == "stable"


def test_dir_bundle_store_reads_version_folder(tmp_path):
    (tmp_path / "3").mkdir()
    (tmp_path / "3" / "x.json").write_text('{"k": 1}')
    assert bundles.DirBundleStore(str(tmp_path)).read("3", "x.json") == b'{"k": 1}'


@pytest.mark.parametrize(("options", "version", "bucket", "prefix"), [
    ([], "7", "model-bundles", "credit_risk/7"),
    (["--model-version", "8"], "8", "new-bundles", "new-width/8"),
])
def test_monitoring_loads_the_matching_roles_bundle(tmp_path, options, version, bucket, prefix):
    from io import BytesIO
    from serving_bundle import SCORING_FILES, sha256_bytes

    files = {name: b"{}" for name in SCORING_FILES}
    files["score_bins.json"] = json.dumps(SCORE_SPEC).encode()
    files["manifest.json"] = json.dumps({"files": {name: sha256_bytes(data) for name, data in files.items()}}).encode()
    manifest_sha = sha256_bytes(files["manifest.json"])

    class S3:
        def get_object(self, *, Bucket, Key):
            assert Bucket == bucket and Key.startswith(f"{prefix}/")
            return {"Body": BytesIO(files[Key.removeprefix(f"{prefix}/")])}

    routing = tmp_path / "routing.json"
    routing.write_text(json.dumps({
        "champion": "7",
        "challenger": "8",
        "manifests": {"7": manifest_sha, "8": manifest_sha},
        # The champion uses the legacy default.
        "roles": {"challenger": {"triton_model": "credit_risk_width_23", "bundle_uri": "s3://new-bundles/new-width/8"}},
    }))
    args = job.build_parser().parse_args([
        "--events-file", "-", "--routing-file", str(routing),
        "--report-out", str(tmp_path / "report.json"), "--prom-file", str(tmp_path / "monitoring.prom"), *options,
    ])
    result = job.run(args, store=bundles.S3BundleStore("http://minio", client=S3()), raw_events=iter(()))
    assert result["model_version"] == version


def test_kafka_event_source_applies_client_security(monkeypatch):
    import sys
    import types
    from datetime import datetime, timezone

    seen = {}

    class FakeConsumer:
        def __init__(self, config):
            seen.update(config)

        def list_topics(self, topic, timeout):
            raise RuntimeError("stop")

        def close(self):
            pass

    fake = types.SimpleNamespace(Consumer=FakeConsumer, TopicPartition=lambda *a: a)
    monkeypatch.setitem(sys.modules, "confluent_kafka", fake)
    monkeypatch.setenv("KAFKA_SECURITY_PROTOCOL", "SASL_SSL")
    monkeypatch.setenv("KAFKA_SASL_USERNAME", "u")
    monkeypatch.setenv("KAFKA_SASL_PASSWORD", "p")
    now = datetime.now(timezone.utc)
    with pytest.raises(RuntimeError):
        list(events.KafkaEventSource("b:9092", "t", now, now).read())
    assert seen["security.protocol"] == "SASL_SSL" and seen["sasl.username"] == "u"
    assert seen["bootstrap.servers"] == "b:9092"


def _parse(*extra):
    return job.build_parser().parse_args(["--events-file", "-", *extra])


def test_explicit_window_needs_both_bounds_with_timezone_and_order():
    assert job._explicit_window(_parse()) is None
    start, end = job._explicit_window(_parse("--window-start", "2026-01-01T00:00:00Z", "--window-end", "2026-01-02T00:00:00+00:00"))
    assert start < end and start.tzinfo is not None
    for bad in (("--window-start", "2026-01-01T00:00:00Z"),
                ("--window-start", "2026-01-01T00:00:00", "--window-end", "2026-01-02T00:00:00Z"),
                ("--window-start", "2026-01-02T00:00:00Z", "--window-end", "2026-01-01T00:00:00Z")):
        with pytest.raises(ValueError):
            job._explicit_window(_parse(*bad))


def test_durable_report_without_a_bounded_window_fails_before_any_work(tmp_path):
    args = _parse("--report-s3-bucket", "reports", "--routing-file", str(tmp_path / "missing.json"))
    with pytest.raises(ValueError, match="bounded window"):
        job.run(args, raw_events=iter([]))


@pytest.fixture
def window_run(tmp_path, monkeypatch):
    routing = tmp_path / "routing.json"
    routing.write_text('{"champion": "7"}')
    source = tmp_path / "events.jsonl"
    source.write_text(json.dumps(make_events([0.1])[0]) + "\n\ninvalid\n")
    monkeypatch.setattr(bundles, "load_bins", lambda *args: (SCORE_SPEC, FEATURE_SPEC))
    args = _parse(
        "--events-file", str(source), "--routing-file", str(routing), "--bundle-dir", str(tmp_path),
        "--report-out", str(tmp_path / "r.json"), "--prom-file", str(tmp_path / "m.prom"),
        "--window-start", "2026-01-01T00:00:00Z", "--window-end", "2026-01-02T00:00:00Z",
    )
    return args, source


@pytest.fixture
def durable_run(window_run, monkeypatch):
    import boto3
    from botocore.exceptions import ClientError

    class FakeS3:
        def __init__(self):
            self.objects = {}
            self.puts = 0
            self.hide_existing_once = False

        def put_object(self, *, Bucket, Key, Body, ContentType, IfNoneMatch):
            assert ContentType == "application/json" and IfNoneMatch == "*"
            self.puts += 1
            if (Bucket, Key) in self.objects:
                raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
            self.objects[Bucket, Key] = Body

        def get_object(self, *, Bucket, Key):
            if self.hide_existing_once or (Bucket, Key) not in self.objects:
                self.hide_existing_once = False
                raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
            return {"Body": io.BytesIO(self.objects[Bucket, Key])}

    s3 = FakeS3()
    monkeypatch.setattr(boto3.session.Session, "client", lambda *args, **kwargs: s3)
    args, source = window_run
    args.report_s3_bucket = "reports"
    return args, source, s3


@pytest.mark.parametrize("concurrent_write", [False, True])
def test_same_window_rerun_uses_the_immutable_report(durable_run, concurrent_write):
    from pathlib import Path

    args, source, s3 = durable_run
    first = job.run(args)
    stored = json.loads(next(iter(s3.objects.values())))
    assert stored["source"] == {"type": "jsonl", "path": str(source), "line_count": 3}
    assert stored["window"] == {"from": "2026-01-01T00:00:00+00:00", "to": "2026-01-02T00:00:00+00:00"}
    assert stored["model_version"] == "7"
    if concurrent_write:
        s3.hide_existing_once = True
        source.write_text("")
    else:
        source.unlink()
    assert job.run(args) == first
    assert json.loads(Path(args.report_out).read_text()) == stored
    assert s3.puts == (2 if concurrent_write else 1)


def test_clickhouse_retry_resumes_after_durable_write(durable_run):
    args, source, s3 = durable_run
    attempts = []

    class FakeClickHouseWriter:
        def insert(self, table, rows):
            assert len(s3.objects) == 1
            attempts.append((table, rows))
            if len(attempts) == 1:
                raise OSError("writer unavailable")
            return len(rows)

    writer = FakeClickHouseWriter()
    assert job.run(args, writer=writer)["sink_failures"] == ["clickhouse"]
    source.unlink()
    assert job.run(args, writer=writer)["sink_failures"] == []
    assert s3.puts == 1
    assert attempts[0] == attempts[1]
    assert attempts[1][0] == "model_monitoring_summary_daily"
    assert attempts[1][1][0]["events"] == 1


def test_kafka_window_report_includes_partition_offsets(window_run, monkeypatch):
    import sys
    from types import SimpleNamespace

    class FakeConsumer:
        def __init__(self, config):
            pass

        def list_topics(self, topic, timeout):
            return SimpleNamespace(topics={topic: SimpleNamespace(partitions={0: None, 1: None})})

        def offsets_for_times(self, partitions, timeout):
            return [partition._replace(offset=offset) for partition, offset in zip(partitions, (5, -1))]

        def get_watermark_offsets(self, partition, timeout):
            return (0, 6 if partition.partition == 0 else 10)

        def assign(self, partitions):
            assert [partition.offset for partition in partitions] == [5]

        def poll(self, timeout):
            return SimpleNamespace(
                error=lambda: None, partition=lambda: 0, offset=lambda: 5,
                timestamp=lambda: (0, 1767225600000), value=lambda: json.dumps(make_events([0.1])[0]),
            )

        def close(self):
            pass

    from collections import namedtuple

    partition = namedtuple("Partition", "topic partition offset", defaults=[None])
    monkeypatch.setitem(sys.modules, "confluent_kafka", SimpleNamespace(Consumer=FakeConsumer, TopicPartition=partition))
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "broker")
    args, _ = window_run
    args.events_file, args.kafka_topic = None, "scoring"
    assert job.run(args)["source"] == {
        "type": "kafka", "topic": "scoring",
        "offsets": {"0": {"start": 5, "end": 6}, "1": {"start": None, "end": 10}},
    }


def test_kafka_read_that_times_out_before_the_end_offsets_is_an_error(monkeypatch):
    import sys
    import types
    from datetime import datetime, timezone

    class Partition:
        offset = 0
        partition = 0

    class FakeConsumer:
        def __init__(self, config):
            pass

        def list_topics(self, topic, timeout):
            return types.SimpleNamespace(topics={topic: types.SimpleNamespace(partitions={0: None})})

        def offsets_for_times(self, partitions, timeout):
            return [Partition()]

        def get_watermark_offsets(self, tp, timeout):
            return (0, 10)

        def assign(self, partitions):
            pass

        def poll(self, timeout):
            return None

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "confluent_kafka", types.SimpleNamespace(Consumer=FakeConsumer, TopicPartition=lambda *a: a))
    now = datetime.now(timezone.utc)
    with pytest.raises(TimeoutError, match="end offsets"):
        list(events.KafkaEventSource("b:9092", "t", now, now).read())


def test_main_exits_nonzero_when_a_sink_failed_after_writing_the_report(monkeypatch):
    monkeypatch.setattr(job, "run", lambda args: {"sink_failures": ["clickhouse"]})
    assert job.main(["--events-file", "-"]) == 2
    monkeypatch.setattr(job, "run", lambda args: {"sink_failures": []})
    assert job.main(["--events-file", "-"]) == 0


def test_replaying_a_version_missing_from_routing_needs_a_pinned_manifest_hash(tmp_path):
    from serving_bundle import SCORING_FILES, sha256_bytes

    n = 1000
    d = tmp_path / "bundles" / "7"
    d.mkdir(parents=True)
    (d / "score_bins.json").write_text(json.dumps(SCORE_SPEC))
    (d / "feature_bins.json").write_text(json.dumps(FEATURE_SPEC))
    for name in SCORING_FILES:
        (d / name).write_text("{}")
    manifest = json.dumps({"files": {path.name: sha256_bytes(path.read_bytes()) for path in d.iterdir()}}).encode()
    (d / "manifest.json").write_bytes(manifest)
    routing = tmp_path / "routing.json"
    routing.write_text(json.dumps({"champion": "9", "manifests": {"9": "0" * 64}}))
    base = ["--events-file", "-", "--routing-file", str(routing), "--bundle-dir", str(tmp_path / "bundles"),
            "--model-version", "7", "--report-out", str(tmp_path / "out" / "r.json"),
            "--prom-file", str(tmp_path / "out" / "m.prom")]

    def run(*extra):
        args = job.build_parser().parse_args([*base, *extra])
        return job.run(args, reader=inputs.InMemoryInputReader(live_inputs(n)), raw_events=iter(make_events(rng.beta(2, 20, n))))

    with pytest.raises(bundles.BundleError) as err:
        run()
    assert err.value.reason == "manifest_not_in_routing"
    assert run("--manifest-sha256", sha256_bytes(manifest))["overall_status"] == "stable"
    with pytest.raises(Exception):
        run("--manifest-sha256", "1" * 64)


def test_a_pinned_hash_cannot_override_the_digest_routing_pins(tmp_path):
    routing = tmp_path / "routing.json"
    routing.write_text(json.dumps({"champion": "7", "manifests": {"7": "a" * 64}}))
    args = job.build_parser().parse_args([
        "--events-file", "-", "--routing-file", str(routing), "--bundle-dir", str(tmp_path),
        "--manifest-sha256", "b" * 64, "--report-out", str(tmp_path / "r.json"), "--prom-file", str(tmp_path / "m.prom")])
    with pytest.raises(ValueError, match="differs from the digest routing pins"):
        job.run(args, reader=inputs.InMemoryInputReader(live_inputs(10)), raw_events=iter(make_events(rng.beta(2, 20, 10))))


def test_missing_clickhouse_writer_credentials_skip_publication_without_failing(durable_run, monkeypatch):
    args, source, s3 = durable_run
    monkeypatch.delenv("CLICKHOUSE_WRITER_USER", raising=False)
    args.publish_clickhouse = True
    assert job.run(args)["sink_failures"] == []
