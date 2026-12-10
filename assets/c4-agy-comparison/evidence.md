# C4 Architecture Evidence Mapping

| Architecture Claim / Element / Edge | Source File(s) |
| --- | --- |
| `applicant`, `staff`, `applicant_portal`, `staff_portal` (Next.js App Router, TypeScript BFFs) | `docs/architecture/components/intake.md` |
| `keycloak` (customers & staff realms, OIDC PKCE S256) | `docs/architecture/components/intake.md` |
| `redis_sessions` (server-side JSON session store) | `docs/architecture/components/intake.md` |
| `app_auth_routes`, `app_oidc_client`, `app_session_store` | `docs/architecture/components/intake.md` |
| `loan_api` -> `postgres_db` (case authorization and persistence) | `docs/architecture/components/intake.md` |
| `debezium` -> `postgres_db`, `debezium` -> `kafka` | `docs/architecture/components/streaming.md` |
| `flink_jobs`, `bureau_worker` -> `external_bureau`, `warehouse_worker` -> `clickhouse` | `docs/architecture/components/streaming.md`, `docs/architecture/components/reporting.md` |
| `feast_materializer` -> `feast_redis` (Lua readiness), `feast_materializer` -> `kafka` | `docs/architecture/components/streaming.md` |
| `knative_sequence` (KafkaSource / KafkaSink) <-> `scoring_service` (`/v1/score-by-id`, CloudEvents) | `docs/architecture/components/scoring.md`, `services/scoring/app.py` |
| `scoring_app`, `scoring_engine`, `model_registry`, `routing_watcher`, `bundle_store`, `feast_source`, `triton_scorer` | `services/scoring/app.py`, `services/scoring/engine.py`, `services/scoring/config.py` |
| `scoring_service` -> `triton` (gRPC), `object_store` (S3/MinIO), `feast_redis` (Redis) | `services/scoring/config.py`, `docs/architecture/components/scoring.md` |
| `kafka` -> `decision_recorder` -> `postgres_db` | `docs/architecture/components/scoring.md` |
| `airflow` -> `dbt` -> `clickhouse`, `superset` -> `clickhouse` | `docs/architecture/components/reporting.md` |
| `kubeflow` -> `mlflow`, `promoter` -> `mlflow` / `triton`, `airflow` -> `kubeflow` / `postgres_db` | `docs/architecture/components/model-lifecycle.md` |
| `monitoring_job` (decision & feature evidence reports) | `docs/architecture/components/model-lifecycle.md` |
