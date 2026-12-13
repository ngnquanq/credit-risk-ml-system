# feature-store

Feast definitions and the stream materialiser. The materialiser reads the three feature topics, writes to the online store (Redis), and publishes `hc.feature_ready` exactly once when every group for an application has arrived, or `hc.feature_timeout` when one is still missing after `FEAST_READINESS_TIMEOUT_S` (E3).

- Code: `feast_repo/` (entities, feature views and services, `stream_processor.py`, the readiness coordinator `readiness.py` with its Lua scripts `readiness_*.lua`)
- Image: `feast_repo/Dockerfile`
- Deploy: `deploy/` (kustomization: Redis, ConfigMaps, registry volume, apply Job, materialiser, HPA)
- Kafka topics are produced by `stream-features` and `loan-api`.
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
| Feature catalog and feature sets (`contracts/feature_catalog`) | Hand-written governance definitions and versioned sets. Each set records the ordered names and preprocessing groups. |
| Feast schemas (`feast_repo/feature_schema/*.json`) | Checked-in JSON. `feast_repo/generate_schemas_from_kafka.py` samples retained JSON messages from the application, external, and DWH Kafka topics. It takes the union of fields except `ts`, chooses each field's most common non-null inferred Feast type, and uses `String` for all-null fields. A topic with no samples leaves its file untouched. Review the output against the producer contract before checking it in. |
| Flink sink columns | Defined by hand in the Flink jobs. Update them separately when the producer contract changes. |
| Training feature order, preprocessing groups, and digest | Training reads the selected feature-set file and exports the frozen contract with the model. Retraining checks the registered model's ordered inputs and digest against the explicit allowlist in `services/warehouse-orchestration/retraining_logic.py`. |
| Reason map | `contracts/feature_catalog/export.py reason-map OUT.json` writes a JSON mapping from explainable feature names to reason codes. `make contracts` writes `contracts/reason_map.json`. The exporter has no Feast schema or Flink output. |

## Adding a governed feature set

1. Add or update the feature definitions and add a new version under
   `contracts/feature_catalog/sets/`. Record its status and ordered features
   with their preprocessing groups. Keep sets already used by models immutable.
2. Verify that every selected feature is available in Feast with the expected
   type. If the producer schema changes, update the producer and Flink sink
   where applicable, sample the resulting Kafka messages, and review the Feast
   schema and feature view changes before applying the registry.
3. If catalog reason codes change, run `make contracts` and review the
   generated reason map. Run the catalog and retraining contract tests for
   feature coverage, governance rules, order, and digest.
4. Train with the new feature-set version and register the model with its
   frozen metadata. A change in input width needs a separate Triton model name
   before serving. To make the set eligible for supervised retraining, add its
   ordered names and digest to the evaluator's allowlist and verify that the
   labeled snapshot supplies those features.
