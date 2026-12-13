# Test Suite

This directory contains the public verification surface for the Home Credit credit-risk platform.

## Layout

- `tests/unit/`: fast tests for domain logic, workflow orchestration, schemas, scoring helpers, Kafka consumers, stream processor behavior, tracing, and infrastructure adapters.
- `tests/integration/`: in-memory API and repository tests that avoid external services.
- `tests/test_load/`: Locust and Kubernetes-oriented load-test harnesses plus investigation notes. These require a deployed stack and are excluded from normal unit/integration runs.

## Recommended Commands

```bash
# Public clone smoke check
PYTHONPATH=. pytest --collect-only -q tests --ignore=tests/test_load

# Unit + integration verification
PYTHONPATH=. pytest tests/unit tests/integration -q

# Load-test helper unit checks only
PYTHONPATH=. pytest tests/test_load/test_prediction_monitor_parsing.py -q
```

Install the locked test environment with `uv sync --locked --extra test`, then install `ruff==0.12.0` (CI pins it; it is not part of the locked extra) and run `make check` for the lint and boundary checks. `make check` stays offline, so it leaves out these CI gates: `make check-portal-types` (needs npm), `make check-release-digests` (release tags only), the `kubectl kustomize` renders of the Triton overlays, the Kubeflow recompile comparison and the Docker image smoke tests. Load tests need a running stack with Triton scoring; see `tests/test_load/`. CI is defined in [.github/workflows/test.yml](../.github/workflows/test.yml).

Two directories have similar names and different jobs:

| Directory | Holds | Examples |
|---|---|---|
| `tests/unit/infrastructure/` | Adapters of the services: clients for the bureau, DWH and other backends, and dependency isolation of the service code | `test_bureau_client.py`, `test_dwh_client.py`, `test_dependency_isolation.py` |
| `tests/unit/infra/` | The platform: rendered manifests, Make targets, deployment and bootstrap scripts, operations checks | `test_deployment_bootstrap.py`, `test_triton_overlays.py` |

CI and `make check` select both. Renaming them by responsibility is a separate change that has to move imports and workflow paths together.

The GitHub Actions workflow splits the suite into coverage gates by area and adds the boundaries, lifecycle-deployment-recorder, infra-tools, pipeline-compiled, lint-contracts and image-smoke jobs, plus a final full-suite job that runs every unit and integration test. `.github/workflows/test.yml` is the list of record.

## Notes

- Integration tests use in-memory or mocked dependencies unless a test explicitly documents otherwise.
- Full E2E load tests require Kubernetes, Kafka, ClickHouse, Feast, and Triton to be running.
- Keep this file aligned with actual paths; avoid hard-coding test counts because they drift quickly.
