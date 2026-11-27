"""Readiness coordinator against real Lua (fakeredis + lupa): exactly one ready or one timeout."""

import itertools
import threading

import pytest

fakeredis = pytest.importorskip("fakeredis")
pytest.importorskip("lupa")

from feast_repo.readiness import ReadinessCoordinator, ReadinessStatus  # noqa: E402

PENDING, FIRST, ALREADY = ReadinessStatus.PENDING, ReadinessStatus.READY_FIRST_TIME, ReadinessStatus.ALREADY_READY
GROUPS = ("application", "external", "dwh")


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def redis_client():
    return fakeredis.FakeRedis(decode_responses=True)


def make(redis_client, clock, **kw):
    return ReadinessCoordinator(redis_client, clock=clock, **kw)


@pytest.mark.parametrize("order", list(itertools.permutations(GROUPS)))
def test_each_arrival_order_gives_exactly_one_ready(redis_client, clock, order):
    rc = make(redis_client, clock)
    results = [rc.register_arrival("1", g) for g in order]
    assert results == [PENDING, PENDING, FIRST]
    assert rc.pending_size() == 0


@pytest.mark.parametrize("dup_group", GROUPS)
@pytest.mark.parametrize("when", ["before_ready", "after_ready"])
def test_duplicate_write_never_fires_a_second_ready(redis_client, clock, dup_group, when):
    rc = make(redis_client, clock)
    results = []
    if when == "before_ready":
        results.append(rc.register_arrival("1", "application"))
        results.append(rc.register_arrival("1", "application"))
    for g in GROUPS:
        results.append(rc.register_arrival("1", g))
    results.append(rc.register_arrival("1", dup_group))
    results.append(rc.register_arrival("1", dup_group))
    assert results.count(FIRST) == 1
    assert results[-1] is ALREADY and results[-2] is ALREADY


def test_unknown_group_is_rejected(redis_client, clock):
    with pytest.raises(ValueError):
        make(redis_client, clock).register_arrival("1", "bureau")


def test_soft_timeout_warns_once_and_changes_nothing(redis_client, clock):
    rc = make(redis_client, clock)
    rc.register_arrival("1", "application")
    clock.t += 29
    assert rc.sweep().soft == []
    clock.t += 2  # 31 s
    result = rc.sweep()
    assert [(s.sk_id_curr, s.missing_groups) for s in result.soft] == [("1", ("external", "dwh"))]
    assert result.timed_out == [] and result.ready_republish == []
    assert rc.sweep().soft == []  # once per application
    assert redis_client.exists("readiness:dispatched:1") == 0  # no marker, no status row
    assert rc.pending_size() == 1
    assert rc.register_arrival("1", "external") is PENDING  # still completable


def test_hard_timeout_gives_exactly_one_timeout_with_missing_groups(redis_client, clock):
    rc = make(redis_client, clock)
    rc.register_arrival("1", "application")
    rc.register_arrival("1", "external")
    first_seen = clock.t
    clock.t += 899
    assert rc.sweep().timed_out == []
    clock.t += 2
    result = rc.sweep()
    assert [(t.sk_id_curr, t.missing_groups, t.first_seen_ts) for t in result.timed_out] == [("1", ("dwh",), first_seen)]
    clock.t += 5
    assert rc.sweep().timed_out == []  # claimed once, republished only after the redispatch age
    assert rc.pending_size() == 0


def test_late_group_after_timeout_is_already_ready(redis_client, clock):
    rc = make(redis_client, clock)
    rc.register_arrival("1", "application")
    clock.t += 901
    assert len(rc.sweep().timed_out) == 1
    assert rc.register_arrival("1", "external") is ALREADY
    assert rc.register_arrival("1", "dwh") is ALREADY


def test_two_replicas_sweeping_claim_one_timeout(redis_client, clock):
    a, b = make(redis_client, clock), make(redis_client, clock)
    a.register_arrival("1", "application")
    clock.t += 901
    found = [len(c.sweep().timed_out) for c in (a, b)]
    assert sorted(found) == [0, 1]


def test_ready_beats_timeout_when_third_group_lands_first(redis_client, clock):
    rc = make(redis_client, clock)
    rc.register_arrival("1", "application")
    rc.register_arrival("1", "external")
    clock.t += 901
    assert rc.register_arrival("1", "dwh") is FIRST
    assert rc.sweep().timed_out == []


def test_timeout_beats_ready_when_sweep_claims_first(redis_client, clock):
    rc = make(redis_client, clock)
    rc.register_arrival("1", "application")
    rc.register_arrival("1", "external")
    clock.t += 901
    assert len(rc.sweep().timed_out) == 1
    assert rc.register_arrival("1", "dwh") is ALREADY


def test_two_replicas_racing_on_the_third_group_give_one_ready(redis_client, clock):
    coordinators = [make(redis_client, clock) for _ in range(2)]
    for i in range(20):
        sk = str(i)
        coordinators[0].register_arrival(sk, "application")
        coordinators[0].register_arrival(sk, "external")
    results, barrier = [], threading.Barrier(2)

    def worker(rc):
        barrier.wait()
        for i in range(20):
            results.append(rc.register_arrival(str(i), "dwh"))

    threads = [threading.Thread(target=worker, args=(rc,)) for rc in coordinators]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(FIRST) == 20 and results.count(ALREADY) == 20


def test_marker_stuck_in_dispatching_is_republished(redis_client, clock):
    rc = make(redis_client, clock)
    for g in GROUPS:
        rc.register_arrival("1", g)  # crash here: claimed, nothing published
    assert redis_client.get("readiness:dispatched:1").startswith("dispatching:")
    clock.t += 59
    assert rc.sweep().ready_republish == []
    clock.t += 2
    assert rc.sweep().ready_republish == ["1"]
    assert rc.sweep().ready_republish == []  # claim bumped: one republisher per window
    clock.t += 61
    assert rc.sweep().ready_republish == ["1"]  # still unconfirmed, try again


def test_confirmed_ready_is_not_republished(redis_client, clock):
    rc = make(redis_client, clock)
    for g in GROUPS:
        rc.register_arrival("1", g)
    rc.confirm_ready("1")
    assert redis_client.get("readiness:dispatched:1") == "dispatched"
    clock.t += 500
    assert rc.sweep().ready_republish == []
    assert rc.register_arrival("1", "dwh") is ALREADY


def test_timeout_stuck_before_delivery_is_republished_then_confirmed(redis_client, clock):
    rc = make(redis_client, clock)
    rc.register_arrival("1", "application")
    first_seen = clock.t
    clock.t += 901
    assert len(rc.sweep().timed_out) == 1  # crash before publish
    clock.t += 61
    again = rc.sweep().timed_out
    assert [(t.sk_id_curr, t.missing_groups, t.first_seen_ts) for t in again] == [("1", ("external", "dwh"), first_seen)]
    rc.confirm_timeout("1")
    assert redis_client.get("readiness:dispatched:1") == "timed_out"
    clock.t += 500
    assert rc.sweep().timed_out == []


def test_coordination_keys_outlive_the_hard_timeout(redis_client, clock):
    rc = make(redis_client, clock)
    rc.register_arrival("1", "application")
    assert redis_client.ttl("readiness:groups:1") > 900 + 60
    for g in GROUPS:
        rc.register_arrival("1", g)
    assert redis_client.ttl("readiness:dispatched:1") > 900 + 60


def test_settings_are_validated(redis_client, clock):
    with pytest.raises(ValueError):
        make(redis_client, clock, key_ttl_s=900)
    with pytest.raises(ValueError):
        make(redis_client, clock, soft_timeout_s=1000)


def test_from_env_reads_the_settings(redis_client, monkeypatch):
    monkeypatch.setenv("FEAST_READINESS_SOFT_TIMEOUT_S", "10")
    monkeypatch.setenv("FEAST_READINESS_TIMEOUT_S", "100")
    monkeypatch.setenv("FEAST_READINESS_REDISPATCH_S", "5")
    rc = ReadinessCoordinator.from_env(redis_client)
    assert (rc.soft_timeout_s, rc.hard_timeout_s, rc.redispatch_s) == (10, 100, 5)
