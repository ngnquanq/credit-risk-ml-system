# E3: Exactly-once application readiness

| Epic | Outcome / KPI | Baseline → target | Size | Depends on |
|---|---|---|---|---|
| [E3 Exactly-once readiness](../02-product/epics.md#e3-exactly-once-application-readiness) | [O1](../01-business/business-outcomes.md#o1-applicants-get-an-answer-fast) fast decision; [O5](../01-business/business-outcomes.md#o5-the-platform-scales-and-survives-failures) no silent loss | Up to 3 readiness events per application, silent drop when a group is missing → exactly 1 readiness **or** 1 timeout per application | M | none |

## Status 2026-11-27: built

Readiness is now exactly once in effect. The design below was built with the amendments from the load-test review. Where this section and the design differ, this section is what the code does.

**What is built**
- `services/feature-store/feast_repo/readiness.py` holds `ReadinessCoordinator`. The Lua scripts `readiness_arrive.lua`, `readiness_confirm.lua` and `readiness_sweep.lua` sit beside it. `redis_coordination.lua` is deleted. The stream processor no longer counts members; it publishes only when the coordinator returns `READY_FIRST_TIME`.
- Tests run the real Lua through fakeredis with `lupa`: `tests/unit/feast/test_readiness.py`.

**Amendments to the design**
1. **The marker has two states.** The first 3/3 write sets `readiness:dispatched:<id>` with NX to `dispatching:<epoch>` and returns `READY_FIRST_TIME`. When the producer confirms delivery of `hc.feature_ready`, the marker becomes `dispatched`. The sweeper hands back every id stuck in `dispatching` for longer than `FEAST_READINESS_REDISPATCH_S`, and the processor publishes it again. A crash between the marker and the publish cannot leave an application stuck. A second publish is harmless because the decision recorder keeps one automated decision ([E5](E5-decision-delivery.md)). The timeout claim has the same two states (`timing_out:<epoch>:<first_seen>`, then `timed_out`).
2. **Two timeouts.** The soft timeout (30 s) writes one structured log line per application (`readiness_soft_timeout_total`). It sends no Kafka event and writes no status row. The hard timeout (900 s) claims the marker with NX and publishes `hc.feature_timeout` with the missing groups. The decision recorder turns that into `manual_review` with reason `features_incomplete`. Claims are atomic, so several replicas can sweep. Coordination keys live 24 h, far longer than the hard timeout.
3. **Extra keys.** `readiness:watch` (soft timeout, each id leaves it after one warning) and `readiness:inflight` (claims not yet confirmed), both sorted sets.
4. **Event body.** `hc.feature_ready` is `{sk_id_curr, ready_at}` (no `source`, no `ts`).

**Settings** (`feast-config` ConfigMap, `services/feature-store/deploy/feast-configmap.yaml`)

| Setting | Default | Meaning |
|---|---|---|
| `FEAST_READINESS_SOFT_TIMEOUT_S` | 30 | log and metric only |
| `FEAST_READINESS_TIMEOUT_S` | 900 | hard timeout, publishes `hc.feature_timeout` |
| `FEAST_READINESS_SWEEP_S` | 15 | sweeper interval |
| `FEAST_READINESS_REDISPATCH_S` | 60 | publish again when a claim was not confirmed |
| `FEAST_READINESS_KEY_TTL_S` | 86400 | life of the coordination keys, must exceed the hard timeout |
| `FEAST_TOPIC_TIMEOUT_FEATURE` | from `TOPIC_FEATURE_TIMEOUT` | filled by kustomize from the shared-topics ConfigMap |

`FEAST_COORDINATION_TTL` is gone. The sections below are the original design; the sweep interval, timeouts and key names above replace the ones in section 5.

**Remaining gap.** The soft timeout only reports. It does not ask the missing source to send its features again, so an application that is slow because one pipeline lost a message waits for the hard timeout and then goes to manual review. Late data still lands in the online store and nothing re-scores. A test against a real Redis (Testcontainers) is not added; fakeredis with Lua covers the scripts. The sweep scripts build key names from a prefix, so they need a single Redis (as today), not Redis Cluster.

## 1. Why

The Feast materialiser decides an application is complete when a Redis set reaches 3 members. The check runs on **every** write, so any later or duplicate write fires `hc.feature_ready` again, and the application is scored again (F-03). If a group never arrives, the set expires after 300 s and nothing happens: no decision, no alert (F-15). [E5 Decision delivery](../02-product/epics.md#e5-decision-delivery-and-status-tracking) (decision delivery) is unsafe until this is fixed.

## 2. Scope

**In**
- A **readiness coordinator** module that owns the rule. Today it is split between `redis_coordination.lua` and an `== 3` check in `stream_processor.py`.
- An atomic "ready exactly once" transition (`SET dispatched:<id> NX`).
- A **timeout sweeper** that turns expired partial sets into `hc.feature_timeout` events.
- Tests against Redis with real Lua (fakeredis with Lua, or a Redis container).

**Out**
- Making Feast consumers at-least-once (manual commit, bounded buffers): [E8 Reliable ops](../02-product/epics.md#e8-reliable-delivery-and-operations).
- Removing the API's dual write: [E1 Intake](../02-product/epics.md#e1-application-intake-and-document-capture)/E9 work. That only removes the source of duplicates; this epic makes duplicates harmless.

## 3. Today

As-built view: [`L3-Feast-Materialiser`](../architecture/c4/docs/images/L3-Feast-Materialiser.svg). The step-by-step coordination is in [sequence S2](../architecture/c4/docs/04-runtime-sequences.md).

```mermaid
sequenceDiagram
    autonumber
    participant W as Online store writer
    participant L as Lua (redis_coordination.lua)
    participant P as stream_processor.py
    participant T as hc.feature_ready
    W->>L: SADD application, EXPIRE 300, SCARD
    L-->>P: 1
    W->>L: SADD external
    L-->>P: 2
    W->>L: SADD dwh
    L-->>P: 3
    P->>T: publish (correct)
    W->>L: SADD external again (duplicate CDC event)
    L-->>P: 3
    P->>T: publish AGAIN (F-03)
    Note over L,P: If dwh never arrives, the key expires and nothing is emitted (F-15)
```

## 4. Target design

### 4.1 C4

Component view [`T-E3-Readiness`](../architecture/c4/docs/images/T-E3-Readiness.svg). The new readiness coordinator is dashed green.

[Full Structurizr view · T-E3-Readiness](../architecture/c4/docs/images/T-E3-Readiness.svg)

### 4.2 Module interface (UML)

```mermaid
classDiagram
    direction LR
    class ReadinessCoordinator {
        <<services/feature-store/feast_repo/readiness.py>>
        +groups: frozenset = application, external, dwh
        +timeout_s: int = 300
        +register_arrival(sk_id_curr: str, group: str) ReadinessStatus
        +expire_incomplete(now: float) list~TimedOut~
    }
    class ReadinessStatus {
        <<enumeration>>
        PENDING
        READY_FIRST_TIME
        ALREADY_READY
    }
    class TimedOut {
        <<value object>>
        +sk_id_curr: str
        +missing_groups: list~str~
        +first_seen_ts: float
    }
    class RedisClient {
        <<external: redis-py>>
    }
    class FeastStreamProcessor {
        <<stream_processor.py>>
        -_flush_batch_to_redis(batch, source)
        -_timeout_sweeper_thread()
    }
    FeastStreamProcessor --> ReadinessCoordinator : register_arrival per row
    FeastStreamProcessor --> ReadinessCoordinator : expire_incomplete every 30 s
    ReadinessCoordinator --> RedisClient : two Lua scripts (DB 1)
    ReadinessCoordinator ..> ReadinessStatus
    ReadinessCoordinator ..> TimedOut
```

Interface rule: callers never see keys, TTLs or Lua. Publishing stays in `FeastStreamProcessor`; it publishes only on `READY_FIRST_TIME` and for each `TimedOut`.

### 4.3 Behaviour

State machine for one application:

```mermaid
stateDiagram-v2
    [*] --> Partial: first group (ZADD pending first_seen)
    Partial --> Partial: second distinct group or a duplicate
    Partial --> Ready: third distinct group and SET dispatched NX succeeds
    Ready --> Ready: any later write returns ALREADY_READY
    Partial --> TimedOut: sweeper finds first_seen older than 300 s and SET dispatched NX succeeds
    Ready --> [*]
    TimedOut --> [*]
```

Sequence (target):

```mermaid
sequenceDiagram
    autonumber
    participant W as Online store writer
    participant RC as ReadinessCoordinator
    participant R as Redis DB 1
    participant P as Processor
    participant T as hc.feature_ready
    participant TO as hc.feature_timeout

    W->>RC: register_arrival(id, dwh)
    RC->>R: EVALSHA arrive.lua
    Note over R: SADD groups:id dwh, EXPIRE groups:id 86400<br/>if new set: ZADD pending first_seen id<br/>if SCARD = 3: SET dispatched:id 1 NX EX 86400<br/>if SET ok: ZREM pending id, return READY_FIRST_TIME<br/>else ALREADY_READY, else PENDING
    R-->>RC: READY_FIRST_TIME
    RC-->>P: READY_FIRST_TIME
    P->>T: publish {sk_id_curr, ready_at}

    W->>RC: register_arrival(id, external) (duplicate)
    RC->>R: EVALSHA arrive.lua
    R-->>RC: ALREADY_READY
    RC-->>P: ALREADY_READY (no publish)

    loop every 30 s
        P->>RC: expire_incomplete(now)
        RC->>R: EVALSHA sweep.lua (ZRANGEBYSCORE pending to now-300)
        Note over R: for each id: SET dispatched:id NX, ZREM pending id<br/>return id, missing groups, first_seen
        R-->>RC: [(id2, [dwh], t0)]
        RC-->>P: [TimedOut(id2, [dwh], t0)]
        P->>TO: publish {sk_id_curr, missing_groups, first_seen_ts}
    end
```

Both scripts set `dispatched:<id>` with `NX`. Whichever runs first (ready or timeout) wins, and the other becomes a no-op. This is what makes "exactly one of ready / timeout" hold across replicas.

## 5. Data contracts

**Redis DB 1 keys** (replaces `feature_coordination:<id>`)

| Key | Type | TTL | Meaning |
|---|---|---|---|
| `readiness:groups:<id>` | set | 24 h | groups that landed |
| `readiness:pending` | sorted set (score = first_seen epoch s) | none, members removed on ready or timeout | applications not yet decided |
| `readiness:dispatched:<id>` | string | 24 h | set exactly once, by ready or by timeout |

**`hc.feature_ready`** (unchanged key `sk_id_curr`; body gets `ready_at`, and drops `source`)

```json
{"sk_id_curr": "215354", "ready_at": "2026-12-03T10:15:01.900Z"}
```

**`hc.feature_timeout`** (new topic, 4 partitions, key `sk_id_curr`)

```json
{"sk_id_curr": "215354", "missing_groups": ["dwh"], "first_seen_ts": 1764756901.2}
```

**Settings** (`FEAST_` prefix): `FEAST_READINESS_TIMEOUT_S=300`, `FEAST_READINESS_SWEEP_S=30`.

## 6. Change list

| File | Change |
|---|---|
| `services/feature-store/feast_repo/readiness.py` | **new**: `ReadinessCoordinator`, `ReadinessStatus`, `TimedOut` |
| `services/feature-store/feast_repo/readiness_arrive.lua`, `readiness_sweep.lua` | **new**: replace `redis_coordination.lua` |
| `services/feature-store/feast_repo/redis_coordination.lua` | delete |
| `services/feature-store/feast_repo/stream_processor.py` | use the coordinator; publish only on `READY_FIRST_TIME`; add the sweeper thread; remove the inline `== 3` logic |
| `platform/foundation/integration/message-broker/04-kafka-init.yaml` | add `hc.feature_timeout` |
| `pyproject.toml` (test extra) | `fakeredis[lua]` |
| `docs/architecture/c4/workspace.dsl` | built: drop `Planned`; close F-03, F-15 |

## 7. Acceptance criteria → tests

| # | Given / When / Then | Test |
|---|---|---|
| AC1 | Given the 3 groups arrive in each of the 6 orders then exactly one `READY_FIRST_TIME` | `tests/unit/feast/test_readiness.py` (fakeredis + Lua), parametrised |
| AC2 | Given any group arrives twice, before or after readiness, then no second `READY_FIRST_TIME` | same |
| AC3 | Given 2 groups and the clock at first_seen + 301 s when `expire_incomplete` then one `TimedOut` with the missing group | same, with `now` injected |
| AC4 | Given an application timed out when its last group arrives late then `ALREADY_READY`, no readiness event | same |
| AC5 | Given 2 coordinators (2 replicas) racing on the third group then exactly one `READY_FIRST_TIME` in total | threads against one fakeredis |
| AC6 | Given the processor with a fake producer when a batch is flushed then publish is called only for `READY_FIRST_TIME` | `tests/unit/consumers/test_stream_processor.py` (rewrite the mock-the-script tests) |

## 8. Test plan by layer

| Layer | What |
|---|---|
| Module interface | AC1–AC5 against fakeredis with Lua: the real scripts run, nothing is mocked inside the module |
| Integration (optional) | Same suite against `redis:7` via Testcontainers |
| Delete | `test_stream_processor.py` tests that mock `coordination_script` to return 3 (they test past the interface) |

## 9. Rollout, rollback, observability

The new keys use a new prefix, so old and new can coexist. Deploy and let the old `feature_coordination:*` keys expire (300 s). Rollback means redeploying the previous image; in-flight applications may then score twice, which is today's behaviour.

Signals: counters `readiness_ready_total`, `readiness_duplicate_total`, `readiness_timeout_total` (log events at least). Size of `readiness:pending` (should stay small). Ratio of `hc.feature_ready` messages to inserted applications (target 1.0).

## 10. Risks and open questions

| Item | Note |
|---|---|
| Timeout value | 300 s is today's TTL. [O1](../01-business/business-outcomes.md#o1-applicants-get-an-answer-fast) targets 15 s p95, so 300 s only catches failures, not slowness |
| fakeredis Lua fidelity | Run AC5 against a real Redis container at least once before merging |
| Late groups after timeout | Data lands in the online store but no rescoring happens; a reviewer handles it ([E5 Decision delivery](../02-product/epics.md#e5-decision-delivery-and-status-tracking)) |
