# Credit warehouse orchestration

`refresh_credit_warehouse` runs daily at 01:00 UTC. It resolves
`TRAINING_SNAPSHOT_PREFIX/latest.json`, verifies the referenced immutable
manifest SHA-256 and every table object's SHA-256, byte count, and row count,
then loads CSVs into a snapshot-specific `application_dwh_stage_<snapshot>_<hash>`
database. The manifest contract is:

```json
{
  "schema_version": 1,
  "snapshot_id": "2026-11-30T00-00-00Z",
  "created_at_utc": "2026-11-30T00:00:00Z",
  "tables": {
    "application_train": {
      "key": "snapshots/2026-11-30T00-00-00Z/application_train.csv",
      "sha256": "<64 lowercase hex characters>",
      "bytes": 123,
      "row_count": 1,
      "format": "csv",
      "checks": {"not_null": ["TARGET"], "unique": ["SK_ID_CURR"]}
    }
  }
}
```

All eight Home Credit tables are required: `application_train`,
`application_test`, `bureau`, `bureau_balance`, `previous_application`,
`pos_cash_balance`, `installments_payments`, and `credit_card_balance`.
`latest.json` has `snapshot_id`, `manifest_key`, and `manifest_sha256`; both
manifest and data keys must remain under `<prefix>/<snapshot_id>/`.

dbt runs the `snapshot` selector (`ml_data_mart/selectors.yml`), which builds the whole project, so the
operational reporting sources must exist too (see `ml_data_mart/README.md`). It builds/tests a versioned
`application_mart_v_<snapshot>_<hash>` database. The hash suffix prevents
database-name collisions when different snapshot ids normalize to the same
slug. A first-seen snapshot id is pinned to its manifest key and digest under
`<prefix>/manifests/<snapshot_id>.json`; reusing the id with changed content
fails before staging. A failed checksum, load check, or
dbt test cannot change either the published pointer or existing
`application_mart` serving tables. On success, the DAG appends one row to
`application_mart_control.publication_events`; the
`application_mart_control.current_publication` view resolves the newest
validated database for new readers. Old version databases are retained for
reproducibility and rollback. The DAG also writes
`<prefix>/published/history/<snapshot_id>.json` followed by
`<prefix>/published/latest.json`; retraining should consume that published
pointer, not the upstream `latest.json`.

The pointer relation columns are `snapshot_id`, `database_name`,
`manifest_key`, `manifest_sha256`, and `published_at_utc`. New consumers should
read the selected version from `current_publication`, then query that database.
Legacy consumers bound to `application_mart` continue to see the existing
serving tables until they are migrated to pointer-aware reads.

## Lab install

Build into Minikube's Docker daemon from the repository root, after confirming
that the node has enough free memory for the chart's 704 MiB aggregate pod
requests plus ClickHouse and existing workloads:

```bash
eval "$(minikube -p mlops docker-env)"
docker build -f services/warehouse-orchestration/Dockerfile \
  -t credit-warehouse-airflow:dev .
kubectl create namespace data-services --dry-run=client -o yaml | kubectl apply -f -
kubectl -n data-services create secret generic warehouse-airflow-crypto \
  --from-literal=fernet-key="$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')" \
  --from-literal=webserver-secret-key="$(openssl rand -hex 32)"
helm dependency build platform/foundation/orchestration/airflow
helm upgrade --install credit-warehouse-airflow platform/foundation/orchestration/airflow \
  --namespace data-services --wait
kubectl apply -f platform/foundation/orchestration/airflow/pushgateway-networkpolicy.yaml
```

Create `warehouse-airflow-secrets` with `AWS_ACCESS_KEY_ID`,
`AWS_SECRET_ACCESS_KEY`, `CLICKHOUSE_USER`, and `CLICKHOUSE_PASSWORD`. Generate a persistent
`warehouse-airflow-crypto` secret with `fernet-key` and
`webserver-secret-key` before install; the chart reads these keys and does not
commit fixed crypto material. The web UI remains ClusterIP and the chart does
not create a default admin account. Configure bucket and prefix
in `platform/foundation/orchestration/airflow/values.yaml`; the sample bucket is `credit-risk-snapshots` and the S3 endpoint points at
the in-cluster training MinIO service. The DAG is paused when created. Unpause
it after the first manifest has been uploaded. Rebuild and restart the
Airflow release when changing DAG code, or use a unique image tag and update
`airflow.images.airflow.tag`.

`evaluate_credit_retraining` is event-triggered and dry-run mode is enabled in
the lab values because Kubeflow Pipelines is not installed in the lab profile.
Dry-run still resolves the alerted model version and downloads that version's
feature contract from MLflow, then validates the published snapshot and builds
the complete candidate run identity. It therefore requires `MLFLOW_TRACKING_URI`,
`MLFLOW_S3_ENDPOINT_URL`, and working Airflow AWS credentials for the MLflow
artifact store, plus network access to both MLflow services. It does not require
`KFP_ENDPOINT` or create a KFP run. To submit runs, disable dry-run and also
configure `KFP_ENDPOINT`, `KFP_NAMESPACE`, and the KFP component's MLflow and
snapshot endpoints. The KFP SDK and dbt run in isolated Python environments to
keep their protobuf dependencies separate from Airflow.

Retraining verifies the fetched CSV checksum again inside the KFP tuning and
training components against `config_json.retraining_source.snapshot_sha256`.
This detects a changed object between DAG validation and KFP consumption.
Candidate run names end with a digest of the complete canonical KFP parameter
object, so long model or snapshot identifiers cannot truncate the idempotency
key.

Publish policy evidence for the evaluated model version before running the
retraining workflow. The reporting publisher writes `policy_strategy_curve`
and `policy_recommendation` rows for the policy-review path. If either table
has no rows for that version, the policy-review step raises
`MissingPolicyEvidence` (a `ValueError`; the DAG task turns it into an `AirflowFailException`, "policy review
package rejected") and names the missing table in the error. Run the
reporting publisher for that version before retrying. Supervised retraining
requires a published snapshot with new labels.

### Contract and migration boundaries

The evaluator validates the registered model's saved feature contract against
the packaged feature catalog and checks the pinned CSV headers and values. It
does not query the live Feast registry or online store, verify that Feast has
materialized these features, or compare online values with the CSV. The
training input remains the pinned labeled CSV; serving metadata is evidence of
the model's declared contract, not proof of current live Feast availability.

Older registered versions without both `feast_metadata.yaml` and
`model/feature_set.json` are rejected. There is no automatic feature-contract
inference or registry migration. Migrate explicitly by producing a new
registered version with those artifacts from the correct catalog revision and
confirming its source run and feature digest. Retraining does not change model
aliases, promote the candidate, or migrate existing serving consumers.

The configured `PUSHGATEWAY_URL` enables the metric
`crs_warehouse_last_publish_timestamp_seconds` at
`/metrics/job/credit_warehouse`. The push happens only after publication and a
Pushgateway outage does not fail an otherwise successful refresh.

## Checking that the two publication pointers agree

A snapshot publication writes the ClickHouse ledger first (the source of truth), then the S3 history object and `published/latest.json`. If a step fails in between, the two sides can name different snapshots. To check, with the same environment as the DAG (`TRAINING_SNAPSHOT_BUCKET`, `CLICKHOUSE_HOST` and credentials):

```bash
python services/warehouse-orchestration/warehouse_refresh.py compare
```

It prints both sides (snapshot id and manifest digest) as JSON and exits 1 when they differ or the S3 pointer is missing. It only reads. The repair is to rerun the publication for the same snapshot id, which rewrites the S3 objects from the ledger; retrying never creates a second publication.
