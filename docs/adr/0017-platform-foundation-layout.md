# ADR-0017: `platform/foundation` holds what everything else runs on; service deployment config sits with the service

## Status

Accepted. Refines the part of [ADR-0015](0015-services-layout-high-cohesion-low-coupling.md) that said `platform/` is expected to become `infra/`.

## Date

2026-11-25

## Deciders

Project owner (solution architect).

## Serves

- **Outcomes:** [O6 Model and platform changes ship safely](../01-business/business-outcomes.md#o6-model-and-platform-changes-ship-safely)
- **Epics:** [E9 Security baseline](../02-product/epics.md), [E11 Identity and access](../02-product/epics.md)
- **Quality attributes:** modifiability, security (smaller blast radius for a change to shared parts)

## Context

`platform/core` held Keycloak and its realms, one Ingress, the loan-api ConfigMap, and three database files (`pgbouncer.ini`, `userlist.txt`, `init-ops-database.sql`) that nothing referenced. `platform/ops` held only the observability stack (logging, monitoring, tracing), not operations in general. Neither name told a reader what belongs there, and `core` collected whatever had no other home.

## Decision

1. **`platform/foundation/`** holds what other things run on, one sub-folder per concern: `identity/` (Keycloak, its database, realms, login theme) and `observability/` (`logging/`, `monitoring/`, `tracing/`). A new sub-folder is added only when something real needs it (for example a certificate issuer or network policy for the shared edge), not in advance.
2. **A service's own deployment config sits with the service.** The loan-api ConfigMap and its Ingress moved to `services/loan-api/deploy/api/` and are applied by that service's kustomization. The Ingress has one rule and one backend, so it is the API's routing, not a shared gateway.
3. **Stale, unreferenced files are deleted**, not moved: the three database files above (the running copies live in `platform/storage/operational-db/`; the old init script also granted `REPLICATION` to the admin user, which the CDC role now replaces) and `platform/core/nginx.conf` (upstreams named after docker-compose containers, a 50 MB body limit for uploads that now go straight to object storage, and load balancing that ingress-nginx does).
4. `platform/ml`, `platform/config` and `platform/environments` keep their places. `platform/data` was split on 2026-11-27 (see the amendment below).

## Alternatives Considered

| Option | Why not |
|---|---|
| Keep `core` and `ops` | The names do not state a rule; `core` kept collecting stray files |
| Split `runtime` (identity, ingress) from `observability` | `runtime` would have held one folder and one file; once the Ingress went to the service, only `identity` remained |
| Move `environments/` out of `platform/` | Suggested by the notebook; costs more path changes for a gain not yet needed. Left for a later decision |

## Consequences

- A reader can tell from the path whether a file is shared (`foundation/`), a stateful or data-moving tier (`storage/`, `analytics/`, `foundation/integration/`) or one service's (`services/<name>/deploy`).
- Every path that named `platform/core` or `platform/ops` changed (Makefile, overlays, tests, CODEOWNERS, handoff docs). Architecture C4 sources and older ADRs still show the old paths and are updated with their own changes.

## Compliance

The infrastructure tests (`tests/unit/infra`) scan `platform/foundation`, `platform/storage` and `platform/analytics` and fail on a hard-coded host, topic or image outside the single sources. `lint-imports` is unaffected.

## Notes

**What the sources support.** The notebook (Richards and Ford, ch. 16 p. 237) separates infrastructure services such as logging, monitoring and authentication from business services; it warns that a common folder with only coincidental cohesion becomes a catch-all (ch. 3 pp. 40 to 41); Twelve-Factor and *Software Engineering at Google* (ch. 23) place a service's configuration with its release. **Not in any source:** the folder names, and treating observability as a soft dependency that deserves its own folder. Those are conventions chosen here.

## Certificate management

`platform/foundation/certificates/` owns the shared cert-manager installation. Run `make k8s-cert-manager` to install its controller and CRDs independently. `make k8s-kserve` runs this prerequisite before installing KServe. The KServe chart owns the namespaced Issuer and Certificate for its webhook. A shared workload issuer can be added when a trust policy and its first consumer are defined.

## 2026-11-27 amendment: integration, storage, analytics

`platform/data` was a mixed bin: stores, event transport and compute lived under one name, and its `k8s/` level repeated what the file types already say. It is split by what each part does:

| New home | Holds | Rule |
|---|---|---|
| `platform/foundation/integration/{message-broker,cdc}` | Kafka, Schema Registry, Kafka UI, topic init, Debezium and its connector init | Only things that move or sync data between systems go here. Gateways, ingress and business services do not. |
| `platform/storage/{operational-db,object-storage}` | PostgreSQL with PgBouncer and its HA variant, MinIO | Transactional and document stores |
| `platform/analytics/data-warehouse` | ClickHouse and the dbt job | The analytical store and the transformations that build it |
| `platform/ml/` | Unchanged | |

The Kafka consumers (`bureau-consumer`, `feature-consumer` and their autoscalers) moved to `services/loan-api/deploy/consumers/`, following decision 2: they run code from `services/loan-api/src/entrypoints`, so their deployment config sits with that service, next to `deploy/decision-recorder/`. The `k8s/` level is dropped under `storage`, `analytics` and `foundation/integration`. `platform/data/.env.data` (git-ignored) moved to `platform/storage/.env.data`.

**Judgement, not from a source.** No source names these folders. The choice of `integration`, `storage` and `analytics` as names, placing the broker and CDC under `foundation` rather than beside `storage`, and the integration rule above are conventions chosen here. What the sources do support is the general direction: separate infrastructure from business services, and keep a service's configuration with its release (see Notes).

Consequences: the Makefile targets, `scripts/`, the infrastructure tests, CODEOWNERS and the handoff docs use the new paths. CODEOWNERS keeps data engineering as owner of `storage`, `analytics`, `foundation/integration` and `services/loan-api/deploy/consumers`. Architecture C4 sources and older ADRs may still show `platform/data` until they are regenerated.
