# scoring

Scores one application. Input: an application id (from the Knative Sequence fed by `hc.feature_ready`) or raw model inputs. It reads the online features from Feast, applies the frozen preprocessing, asks Triton for the probability and SHAP values, applies the decision policy and returns a decision event (band, score, reason codes, versions, optional `shadow`).

The model is data, not an image: one Knative Service `scoring` serves every version. Which versions score comes from the ConfigMap `scoring-routing` (mounted as a file, re-read every 5 s); the promoter is its only writer.

- Code: `app.py` (endpoints, `/metrics`), `engine.py` (one decision, shadow), `registry.py` + `bundles.py` (routing, verified bundles), `routing.py`, `features.py` (Feast), `triton.py` (gRPC client), `explain.py` (reason codes), `policy.py` (score to band), `config.py`
- Bundles: `model-bundles/credit_risk/<version>/` in the serving MinIO. Every file is checked against `manifest.json`, and the manifest against the hash in the routing file. A bundle that fails is not used.
- Handler fallback returns manual review with reason `model_unavailable` for requests that reach scoring without a usable champion or encounter a Triton error or timeout (default 300 ms). The challenger never changes the decision.
- Image: `Dockerfile` (build context is the repo root); copies `scoring/`, `libs/preprocessing`, `libs/observability`. No Feast repo files: the registry is read from object storage and `feature_store.yaml` is written from the environment.
- Deploy: `deploy/` holds the Knative Service, the routing ConfigMap, the NetworkPolicy and the Knative wiring (Sequence, KafkaSource, KafkaSinks).
- Uses: `libs/preprocessing`, `libs/observability`. Does not import any other service (`lint-imports`).
- Test: `pytest tests/unit/scoring`
- Run in the cluster: `make build-scoring`, `make k8s-scoring`, `make k8s-scoring-pipeline`

## Startup and event delivery

The deployed readiness probe requires a loaded champion bundle. With empty routing or an unusable champion bundle, `/readyz` returns 503 and Knative can withhold traffic from scoring. `/livez` reports process liveness, and `/healthz` reports the loaded champion. Verify the first approved route and a recorded model-backed decision before opening the test submission path.

If scoring is unreachable, the Sequence retries delivery, then sends the event to the scoring DLQ. The decision recorder handles the dead letter as a manual-review fallback. To verify this on an isolated deployment, exercise empty routing and a routed but unavailable bundle in separate runs. For each, send a fresh synthetic application through the normal event path, confirm readiness and retry behavior, and check the DLQ and recorded outcome. Restore the approved route and verify a new application after recovery. [Scoring incident and recovery checks](../../docs/runbooks/scoring-down.md)
