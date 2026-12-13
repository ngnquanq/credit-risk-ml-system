# feature-store

Feast definitions and the stream materialiser. The materialiser reads the three feature topics, writes to the online store (Redis), and publishes `hc.feature_ready` exactly once when every group for an application has arrived, or `hc.feature_timeout` when one is still missing after `FEAST_READINESS_TIMEOUT_S` (E3).

- Code: `feast_repo/` (entities, feature views and services, `stream_processor.py`, the readiness coordinator `readiness.py` with its Lua scripts `readiness_*.lua`)
- Image: `feast_repo/Dockerfile`
- Deploy: `deploy/` (kustomization: Redis, ConfigMaps, registry volume, apply Job, materialiser, HPA)
- Uses: Kafka topics produced by `stream-features` and `loan-api`. The schemas in `feast_repo/feature_schema` are sampled from the live Kafka topics by `feast_repo/generate_schemas_from_kafka.py` and checked in; they are not generated from the feature catalog (`contracts/feature_catalog/export.py` only writes the reason map, generating Feast and Flink columns from the catalog is not implemented)
- Test: `pytest tests/unit/consumers/test_stream_processor.py tests/unit/training/test_catalog.py`
- Run in the cluster: `make k8s-feature-registry`

The materialiser commits Kafka offsets after each online write and readiness coordination. If a batch fails, the group resumes from its last committed offset. A new group with no committed offset starts at the earliest retained record.

## Recovering the online store

The lab Redis (`deploy/redis-deployment.yaml`) is disposable: no volume, so a pod restart empties it. The eks-oss overlay keeps a volume with append-only persistence; the aws-managed target uses a managed store. What an empty store means:

- Applications already decided are not affected: the decision and its features are stored by the decision recorder.
- Applications in flight lose the feature groups already written, so readiness waits and then publishes `hc.feature_timeout` instead of `hc.feature_ready`.

To rebuild after the store is lost, the materialiser must read the topics again. Each source has its own consumer group, `feast-materializer-application`, `feast-materializer-external` and `feast-materializer-dwh`. With the materialiser scaled to zero, reset each group's offsets to the earliest retained record (`kafka-consumer-groups.sh --reset-offsets --to-earliest --execute --group <group> --topic <topic>`), scale it back up, and watch the lag reach zero. Only records still inside the topics' retention are replayed; features older than the retention cannot be rebuilt from Kafka and come back when the source publishes them again. Do not reset the groups while applications are being submitted unless you accept a burst of re-processed events.

## Where each artifact comes from

| Artifact | Source today |
|---|---|
| Feature catalog and feature sets (`contracts/feature_catalog`) | Hand-written definitions and set files; the reference for governance checks |
| Feast schemas (`feast_repo/feature_schema/*.json`) | Sampled from Kafka, then committed |
| Flink sink columns | Hand-written in the Flink jobs |
| Training feature order, numeric membership and hashes | Enforced in `services/model-lifecycle/training` (`feature_preprocessing.py`, `serving_export.py`), checked against the catalog set at registration |
| Reason map | Generated: `make contracts` |

## Adding a governed feature set

1. Add the set file under `contracts/feature_catalog/sets/` (immutable once a model uses it) and its definitions; run `pytest tests/unit/training/test_catalog.py`.
2. Update the Feast schema by sampling the topics again (`generate_schemas_from_kafka.py`) and the Flink sink columns by hand; both are separate edits today, so review them against the set.
3. Train and register under a new serving model name when the input width changes (see the E2 handoff note on width changes).
4. Run `make contracts` and commit the reason map.

A set that passes the catalog checks can still be rejected at registration because training enforces its own order and membership; fix the set, not the training code, unless the catalog is wrong.
