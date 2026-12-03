# KEDA

Scales the Kafka consumers on consumer-group lag (ADR-0029). The HPA on `api-service` (CPU) is not touched.

| Workload | Namespace | Consumer group (env `CONSUMER_GROUP_ID`) | Topics | Replicas |
|---|---|---|---|---|
| `bureau-consumer` | data-services | `bureau-consumer-group` | CDC topic of loan applications | 2 to 4 |
| `feature-consumer` | data-services | `feature-consumer-group` | CDC topic of loan applications | 2 to 4 |
| `decision-recorder` | api-gateway | `decision-recorder` | scoring, feature timeout, scoring DLQ | 2 to 4 |

- Install the operator: `make k8s-keda` (Helm chart version pinned in `make/keda.mk`).
- Apply the ScaledObjects: `make k8s-keda-scaledobjects`. It first deletes `bureau-consumer-hpa` and `feature-consumer-hpa`
  (pinned at 2 replicas, and a second autoscaler on the same Deployment fights KEDA's own HPA).
  `kubectl apply -k services/loan-api/deploy/consumers/` brings those two HPAs back: run the KEDA target again afterwards.
- Bootstrap servers, group id and the CDC topic come from the environment of the target container (`*FromEnv`), so there
  is no second copy of them. The scoring topics come from the `shared-topics` ConfigMap through kustomize replacements.
- Max replicas stay at or below the partition count of the topics (8 from `create_topics.py`); a replica beyond that is idle.
- Not installed on the lab by the repo work: run the two targets when the lab has the memory (KEDA uses about 0.3 GiB).
- Lab Kafka is plaintext, so the triggers have no authentication. On the AWS targets (SASL/TLS listeners) each trigger needs a
  `TriggerAuthentication` (`sasl`, `tls`) from the `kafka-client-credentials` Secret; add it with those overlays.
