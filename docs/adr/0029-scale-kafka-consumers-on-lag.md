# ADR-0029 — Scale the Kafka consumers on consumer-group lag with KEDA

## Status

Accepted.

## Date

2026-12-03

## Deciders

Solution architect, platform engineer.

## Serves

- **Outcomes:** [A decision within seconds under load](../01-business/business-outcomes.md)
- **Epics:** [E4 Real-time scoring](../02-product/epics.md#e4-real-time-scoring), [E8 Reliable delivery and operations](../02-product/epics.md#e8-reliable-delivery-and-operations)
- **Quality attributes:** performance efficiency, elasticity

## Context

`bureau-consumer`, `feature-consumer` and `decision-recorder` read Kafka in consumer groups. The two enrichment consumers had
a CPU based HPA that was pinned at two replicas (min equal to max): in the 2026-11-29 load run every CPU driven scale
change rebalanced the group, and a removed member left its partitions unread until the session timed out (30 to 50 s
first-decision spikes). One consumer used at most 0.3 of 2 cores at 200 applications/s, so CPU stayed low while a backlog
could still build behind a slow ClickHouse or a bureau retry storm. The work of a consumer is waiting on I/O, so CPU does not
measure how far behind it is. The number of unread messages in its group does.

## Decision

We will scale the three consumers with KEDA `ScaledObject`s on the lag of their consumer group, and keep the CPU HPA on
`api-service` (a synchronous HTTP service whose load is CPU).

1. Trigger: `kafka`, `lagThreshold` 200 messages per replica for the enrichment consumers and 100 for the recorder
   (a decision waiting in `hc.scoring` is an applicant waiting). The recorder has one trigger per topic it reads; the
   largest wins.
2. Bounds: min 2 (a member survives a pod restart, the recorder's PodDisruptionBudget assumes two), max 4 on the lab node and
   never above the 8 partitions of the topics.
3. Damping to limit rebalances: scale up by at most two pods per minute after 30 s, scale down one pod per five minutes after a
   five minute window, `cooldownPeriod` 300 s.
4. Bootstrap servers, group id and CDC topic are read from the target container's environment (`*FromEnv`), the scoring
   topics from `shared-topics`: no second copy to drift.
5. Install: `make k8s-keda` (Helm chart pinned in `make/keda.mk`), then `make k8s-keda-scaledobjects`, which first deletes the two
   pinned HPAs (two autoscalers on one Deployment fight). `make k8s-keda-remove` restores them.

## Alternatives Considered

- CPU HPA with real bounds: rebalances on a signal that does not track backlog; rejected by the 2026-11-29 run.
- Fixed replicas (the current state): simple, but a backlog is not absorbed and idle capacity is not released.
- Knative or Kafka-native autoscaling of the consumers: the consumers are plain Deployments with manual commits; moving
  them is a larger change than the operator.

## Consequences

### Positive

Replicas follow the backlog; a lag spike adds members and an idle system returns to two. The recorder scales on the delay
the applicant feels.

### Negative

One more operator (about 0.3 GiB) on a lab node that is already tight, so it is installed on demand, not by `k8s-streaming`.
Scale changes still rebalance a group; the damping reduces how often, not whether.

### Risks

Max replicas above the partition count would be idle (a test checks the bound). On the AWS targets with SASL listeners the
scaler needs a `TriggerAuthentication`; the lab Kafka is plaintext. A consumer that hangs without committing shows as
growing lag and scales out, which adds load to whatever is slow: alert on lag at the maximum (existing consumer-lag rules).

## Compliance

`tests/unit/infra/test_keda.py` renders the manifests: group ids match the Deployments, bounds, damping, and the HPA names
the make target deletes exist.

## Verification

Render with `kubectl kustomize platform/foundation/keda/scaledobjects`. On the lab (later): produce a backlog on the CDC topic
and watch `kubectl get hpa -n data-services` scale `keda-hpa-bureau-consumer` and back.

## Notes

Manifests: `platform/foundation/keda/`. Lag, not CPU, is also the signal the repo's consumer-lag alert uses.
