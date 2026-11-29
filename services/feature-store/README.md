# feature-store

Feast definitions and the stream materialiser. The materialiser reads the three feature topics, writes to the online store (Redis), and publishes `hc.feature_ready` exactly once when every group for an application has arrived, or `hc.feature_timeout` when one is still missing after `FEAST_READINESS_TIMEOUT_S` (E3).

- Code: `feast_repo/` (entities, feature views and services, `stream_processor.py`, the readiness coordinator `readiness.py` with its Lua scripts `readiness_*.lua`)
- Image: `feast_repo/Dockerfile`
- Deploy: `deploy/` (kustomization: Redis, ConfigMaps, registry volume, apply Job, materialiser, HPA)
- Uses: Kafka topics produced by `stream-features` and `loan-api`. The schemas in `feast_repo/feature_schema` are generated from the feature catalog
- Test: `pytest tests/unit/consumers/test_stream_processor.py tests/unit/training/test_catalog.py`
- Run in the cluster: `make k8s-feature-registry`

The materialiser commits Kafka offsets after each online write and readiness coordination. If a batch fails, the group resumes from its last committed offset. A new group with no committed offset starts at the earliest retained record.
