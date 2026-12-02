"""The lab-only bureau simulator (ADR-0024): deterministic mapping, share, guards, and what the consumer publishes."""

import asyncio
from collections import Counter
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from infrastructure.external import bureau_sim as sim

APPLICANTS = list(range(100001, 100501))


def test_mapping_is_deterministic_and_salted():
    first = sim.map_reference("900000123", 1.0, "s", APPLICANTS)
    assert first in APPLICANTS and first == sim.map_reference("900000123", 1.0, "s", APPLICANTS)
    assert sim.map_reference("900000123", 1.0, "other", APPLICANTS) != first or len(APPLICANTS) == 1


def test_share_is_respected_over_many_references():
    hits = sum(sim.map_reference(str(900_000_000 + i), 0.6, "s", APPLICANTS) is not None for i in range(4000))
    assert 0.55 < hits / 4000 < 0.65


def test_share_zero_and_one_and_no_applicants():
    refs = [str(900_000_000 + i) for i in range(200)]
    assert all(sim.map_reference(r, 0.0, "s", APPLICANTS) is None for r in refs)
    assert all(sim.map_reference(r, 1.0, "s", APPLICANTS) is not None for r in refs)
    assert sim.map_reference("1", 1.0, "s", []) is None


def test_the_picked_applicants_are_spread_out():
    picked = Counter(sim.map_reference(str(900_000_000 + i), 1.0, "s", APPLICANTS) for i in range(5000))
    assert len(picked) > 400  # not a handful of applicants


def test_simulator_loads_the_applicants_once():
    loader = MagicMock(return_value=[3, 1, 2])
    simulator = sim.KaggleSimulator(1.0, "s", loader)
    results = {simulator.lookup_id(str(i)) for i in range(50)}
    assert results <= {1, 2, 3} and loader.call_count == 1


def test_invalid_share_is_refused():
    with pytest.raises(ValueError):
        sim.KaggleSimulator(1.5, "s", list)


def test_default_provider_is_the_real_one():
    assert sim.provider_from_env(list, {}) is None
    assert sim.provider_from_env(list, {"BUREAU_PROVIDER": "clickhouse"}) is None


def test_simulator_needs_the_dev_acknowledgement():
    with pytest.raises(RuntimeError, match="dev environment only"):
        sim.provider_from_env(list, {"BUREAU_PROVIDER": "kaggle-sim"})
    ok = sim.provider_from_env(list, {"BUREAU_PROVIDER": "kaggle-sim", "BUREAU_SIM_ENVIRONMENT": "dev", "BUREAU_SIM_SHARE": "0.6"})
    assert isinstance(ok, sim.KaggleSimulator) and ok.share == 0.6


def test_unknown_provider_is_an_error():
    with pytest.raises(ValueError):
        sim.provider_from_env(list, {"BUREAU_PROVIDER": "experian"})


def test_no_target_but_the_lab_selects_the_simulator():
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    offenders = []
    for base in ("platform/targets", "infra", "services/loan-api/deploy"):
        for path in (root / base).rglob("*"):
            if path.is_file() and path.suffix in {".yaml", ".yml", ".tf", ".json", ".env"}:
                if "BUREAU_PROVIDER" in path.read_text(encoding="utf-8", errors="ignore"):
                    offenders.append(str(path.relative_to(root)))
    assert offenders == []


# --- the consumer ------------------------------------------------------------------------------------------------

from entrypoints.bureau_consumer import ExternalBureauService, bureau_segment  # noqa: E402


def service(monkeypatch, **env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    with patch("entrypoints.bureau_consumer.Consumer"), patch("entrypoints.bureau_consumer.Producer"):
        return ExternalBureauService()


def test_consumer_segment_rule():
    assert [bureau_segment(n, 2) for n in (0, 1, 2, 9)] == ["no_hit", "thin", "thick", "thick"]


def test_real_provider_looks_up_the_application_id_and_adds_codes(monkeypatch):
    svc = service(monkeypatch)
    rows = {"sk_id_curr": 900000001, "bureau": [{"sk_id_bureau": 1, "sk_id_curr": 900000001}], "bureau_balance": []}
    with patch("entrypoints.bureau_consumer.fetch_bureau_by_loan_id", AsyncMock(return_value=rows)) as fetch, \
         patch("entrypoints.bureau_consumer.fetch_external_scores", AsyncMock(return_value={})):
        raw = asyncio.run(svc.fetch_and_prepare_raw_data("900000001"))
    fetch.assert_awaited_once_with(900000001)
    assert (raw["bureau_trades"], raw["bureau_segment"]) == (1, "thin")


def test_simulated_hit_reads_the_borrowed_applicant_and_publishes_under_the_new_id(monkeypatch):
    svc = service(monkeypatch)
    svc.simulator = sim.KaggleSimulator(1.0, "s", lambda: [111111])
    borrowed = {"sk_id_curr": 111111, "bureau": [{"sk_id_bureau": 7, "sk_id_curr": 111111}, {"sk_id_bureau": 8, "sk_id_curr": 111111}],
                "bureau_balance": [{"sk_id_bureau": 7, "sk_id_curr": 111111, "months_balance": -1}]}
    scores = {"sk_id_curr": 111111, "ext_source_1": "0.5", "ext_source_2": None}
    with patch("entrypoints.bureau_consumer.fetch_bureau_by_loan_id", AsyncMock(return_value=borrowed)) as fetch, \
         patch("entrypoints.bureau_consumer.fetch_external_scores", AsyncMock(return_value=scores)) as ext:
        raw = asyncio.run(svc.fetch_and_prepare_raw_data("900000002"))
    fetch.assert_awaited_once_with(111111)
    ext.assert_awaited_once_with(111111)
    assert raw["sk_id_curr"] == "900000002"
    assert {r["sk_id_curr"] for r in raw["bureau"] + raw["bureau_balance"]} == {900000002}
    assert raw["external_scores"]["sk_id_curr"] == 900000002  # the borrowed id is nowhere in the message
    assert "111111" not in str(raw)
    assert (raw["bureau_trades"], raw["bureau_segment"]) == (2, "thick") and raw["external_scores"]["ext_source_1"] == 0.5


def test_simulated_miss_stays_a_real_lookup(monkeypatch):
    svc = service(monkeypatch)
    svc.simulator = sim.KaggleSimulator(0.0, "s", lambda: [111111])
    empty = {"sk_id_curr": 900000003, "bureau": [], "bureau_balance": []}
    with patch("entrypoints.bureau_consumer.fetch_bureau_by_loan_id", AsyncMock(return_value=empty)) as fetch, \
         patch("entrypoints.bureau_consumer.fetch_external_scores", AsyncMock(return_value={})):
        raw = asyncio.run(svc.fetch_and_prepare_raw_data("900000003"))
    fetch.assert_awaited_once_with(900000003)
    assert raw["bureau_segment"] == "no_hit"
