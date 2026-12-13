# Test environment runbook

The test environment is the Minikube lab (profile `mlops`) plus the AWS Emulator container (`crs-aws-emulator`, `https://192.168.49.50:9297`). The `test-env-*` scripts run only with `ENV=test`. Use the staged lab bootstrap on a fresh profile and the warm start to apply the test overlay or recover it after a reboot.

## Cold-start the lab base

Use Docker, Minikube, kubectl, Helm and a Python interpreter. Start the profile configured by `k8s-up` (Kubernetes v1.32.0 by default, Calico, the `mlops` Docker network, and the ingress and storage add-ons). On a CPU-only machine pass `MINIKUBE_GPUS=` here and use `TRITON_DEVICE=cpu` throughout serving and test startup. Changing the Kubernetes version of an existing profile resets the cluster.

Run each stage only after the previous readiness checks pass.

1. Start Minikube and prepare certificate and Prometheus APIs. The API base contains a ServiceMonitor and the recorder base contains a PodMonitor. Both CRDs must be established before `k8s-core`, even if the full monitoring stack is deferred.

   ```bash
   make k8s-up
   kubectl config use-context mlops
   kubectl wait --for=condition=Ready node --all --timeout=300s
   make k8s-certificates
   crds=platform/foundation/observability/monitoring/kube-prometheus-stack/crds
   kubectl apply -f "$crds/crd-servicemonitors.yaml" -f "$crds/crd-podmonitors.yaml"
   kubectl wait --for=condition=Established --timeout=120s \
     crd/servicemonitors.monitoring.coreos.com crd/podmonitors.monitoring.coreos.com
   ```

2. Export the runtime credentials required by `k8s-core`. Build the API and consumer images, then install the database, PgBouncer, object store, Kafka, Debezium, ClickHouse, API and recorder. While `k8s-core` runs on a fresh profile, run `scripts/lab/hostpath_ownership.sh mlops` in another terminal after the relevant StatefulSet pods and PVC directories appear. Repeat for later PVCs if a non-root workload is blocked on volume ownership.

   ```bash
   make build-api build-consumers
   make k8s-core
   kubectl -n data-services rollout status deploy/debezium-connect --timeout=300s
   kubectl -n data-services rollout status deploy/data-minio-server --timeout=300s
   kubectl -n api-gateway rollout status deploy/api-service --timeout=300s
   kubectl -n api-gateway rollout status deploy/decision-recorder --timeout=300s
   ```

3. Deploy the streaming base. `k8s-streaming` builds Flink, creates the Kafka topics and applies both submit Jobs. On a fresh disposable broker the jobs start at the earliest retained offsets. Use the [Flink policy and verification steps](../runbooks/flink-restore.md) for existing broker data or durable recovery.

   ```bash
   make k8s-streaming
   kubectl -n data-services rollout status deploy/flink-jobmanager --timeout=300s
   kubectl -n data-services rollout status deploy/flink-taskmanager --timeout=300s
   kubectl -n data-services rollout status deploy/feature-consumer --timeout=300s
   kubectl -n data-services rollout status deploy/bureau-consumer --timeout=300s
   ```

4. If using warehouse or snapshot training data, load it with `make k8s-load-dwh` and install training storage with `make k8s-training-data-storage`. Wait for the data-load jobs and training MinIO before running `make k8s-export-training-snapshot`. Proceed to serving before enabling test submissions.

### Serving and first decision

Use the [serving image commands in the lab quickstart](../../README.md#lab-cluster-minikube) before the Knative step. Match `TRITON_DEVICE` for Triton, the promoter and the subsequent warm start.

1. Run `make k8s-model-registry` and check that MLflow is reachable through `make pf-mlflow`. Run `make k8s-model-serving`, wait for `kubectl -n model-serving rollout status deploy/serving-minio --timeout=300s`, then run `make k8s-model-buckets` to provision the Triton, bundle and Feast storage access.
2. Run `make k8s-feature-registry` if you can publish the Feast image to Docker Hub. If the checked-in image is already available to the cluster, apply the same manifests with `kubectl apply -k services/feature-store/deploy`. Wait for `kubectl -n feature-registry wait --for=condition=complete job/feast-apply --timeout=300s` and `kubectl -n feature-registry rollout status deploy/feast-stream --timeout=300s`.
3. Run `make k8s-knative-complete` to install Knative and the scoring pipeline. Run `make k8s-triton k8s-promoter`, then follow the [approval and promotion procedure](../architecture/model-serving.md#operator-runbook). Complete the [version and routing checks](../runbooks/scoring-down.md#verify-serving-and-the-recorded-outcome) before submitting. A running Triton pod can have an empty repository.
4. For the emulator smoke, apply the warm-start overlay below and verify both Flink jobs. Use a fresh synthetic submission that is eligible for scoring and confirm one recorded automated decision with the expected model version. Use the [lab quickstart](../../README.md#lab-cluster-minikube) for identity and portals, and the [lifecycle instructions](../../services/model-lifecycle/README.md#daily-monitoring-and-reporting) for model monitoring and reporting.

## Before warm start

Start a stopped, previously provisioned profile with `make k8s-up` and select its context. Check this inventory before applying the overlay. Resolve missing resources or rollouts at the corresponding bootstrap stage.

| Area | Required inventory |
|---|---|
| Cluster APIs | Minikube node and storage provisioner, cert-manager, Prometheus monitor CRDs, Knative Serving, Eventing and Kafka APIs |
| Core | PostgreSQL, PgBouncer, Kafka and the topic creation Job, Debezium, ClickHouse and document MinIO in `data-services`. API and decision recorder in `api-gateway`. |
| Streams | Flink JobManager and TaskManager, bureau and feature consumers, and both Flink jobs ready for the intended broker |
| Serving | MLflow, serving MinIO and buckets, Triton and promoter, Feast registry and Redis, Feast stream and scoring. Check the active champion before sending traffic. |
| Smoke identity | Keycloak staff and customer realms and the lab applicant portal client credentials |

```bash
kubectl get nodes
kubectl get crd servicemonitors.monitoring.coreos.com podmonitors.monitoring.coreos.com \
  services.serving.knative.dev sequences.flows.knative.dev kafkasources.sources.knative.dev
kubectl -n data-services get sts,deploy,job
kubectl -n api-gateway get deploy
kubectl -n model-registry get deploy,sts
kubectl -n model-serving get deploy
kubectl -n feature-registry get deploy,job
kubectl -n kserve get ksvc,sequence,kafkasource
kubectl -n identity get sts
```

`test-env-up` can start a plain Minikube profile and continue to overlay work without this inventory. Its readiness checks stop the command when a workload does not become ready, and it exits with code 3 when a required Flink job is missing.

## Commands

| Command | What it does |
|---|---|
| `make test-env-up TARGET=eks-oss` | Idempotent. Starts Minikube if it is stopped, starts the emulator if it is not running, runs `terraform init` and `apply -var-file=test.tfvars` (auto-approve is limited to test), renders the outputs, puts the emulator CA and key pair into the cluster (`emulator-prepare.sh`), writes the Secrets Manager values from `.env` (and `~/crs-lab.env`, `~/crs-serving.env`) with `put_secrets.py --apply`, applies the overlay (`make k8s-target-eks-oss ENV=test`), waits for the platform and checks both Flink jobs before reporting success. |
| `make test-env-up TARGET=aws-managed CONFIRM_KAFKA_SWITCH=1` | Switches the platform to the emulator MSK broker. Uses the same Terraform apply and emulator CA as the direct managed command. Registers Debezium and waits for its tasks. Reapplies the Feast registry Job if the registry bucket is empty. |
| `make test-env-e2e` | `api_flow_identity.sh up`, `scripts/e2e/api_flow.py`, then the checks below. `api_flow_identity.sh down` always runs (trap). JSON summary on stdout, non-zero exit on any failed check. |
| `make test-env-status` | Read-only table: Minikube, emulator, key deployments, running Flink jobs, applications with PII wrapped by an emulator key. |
| `make test-env-down` | Stops the emulator (every resource, key and secret in it is gone). Minikube keeps running unless `STOP_MINIKUBE=1`. |

Kubernetes operations use the selected Minikube profile in an isolated kubeconfig. Startup refuses an API server mismatch. `TRITON_DEVICE=gpu` and `SKIP_ESO=1` pass through to the target.

The Feast rollout requires the `feast-repo:v19` image. Publish it through the existing image release process before applying the overlays.

Set `PYTHON` to an interpreter with `boto3`. The test startup script checks this before provisioning.

## e2e checks

1. `api_flow.py` passes every check.
2. Exactly one automated decision row (`application_status_log.automated_decision`) per application submitted during the run.
3. `hc.feature_ready` grew by exactly the number of applications (edge-triggered readiness, no duplicates).
4. `hc.enrichment.dlq` did not grow.
5. The application read back through the API carries the applicant's name decrypted (KMS unwrap works) and the citizen id masked.
6. The synthetic application appears on the feature readiness and scoring topics.
7. Triton's model repository is an `s3://` URL and at least one model is READY.

Exit codes of the e2e script are 0 for success, 1 for a failed check, and 3 when either required Flink job is unavailable.

For the `eks-oss` lab that uses in-cluster MinIO for documents, the presigned upload URL may name a Kubernetes-only service. From the lab host, forward that service to loopback before running the smoke:

```bash
kubectl -n data-services port-forward --address 127.0.0.1 svc/data-minio-server 19000:9000
```

In a second terminal run `UPLOAD_BASE=http://127.0.0.1:19000 make test-env-e2e TARGET=eks-oss ENV=test`. The override changes the upload origin for the smoke client and preserves the signed form fields. Stop the forward after the run.

The same smoke entry point supports both targets. Run `make test-env-e2e TARGET=eks-oss ENV=test` or `make test-env-e2e TARGET=aws-managed ENV=test` after the selected overlay is active. Export the lab applicant portal client secret before running. The check reads Kafka offsets through the deployed feature consumer, refuses a mismatched broker, and records runtime image IDs and ready Triton model versions in the JSON. Save each result separately and compare image IDs and model versions before comparing behavior. In the managed emulator run, PostgreSQL and Redis remain in-cluster.

## Flink recovery

Startup and the smoke test require both the CDC application ETL and bureau aggregation jobs in `RUNNING` state. Run `make build-flink MINIKUBE_PROFILE=mlops` after updating the Flink source. If either job is unavailable, stop any remaining old Flink jobs and run the recovery target for the selected broker.

```bash
make test-env-flink-recover TARGET=eks-oss
make test-env-flink-recover TARGET=aws-managed
```

Run only the command for your active target. The repository checkpoint target restores the latest checkpoint for each job. With no checkpoint, the default is `earliest-offset`. Use only checkpoints from the current broker generation. If the broker was recreated, review and retire its previous checkpoint prefix before submitting jobs. To deliberately discard older events on a disposable test broker, use `FLINK_COLD_START_MODE=latest-offset` on the recovery target after confirming that no compatible checkpoint should be restored.

After switching to a fresh managed broker, run `make test-env-e2e TARGET=aws-managed ENV=test` with both jobs submitted to that broker. Check the feature readiness events, scoring events, and the recorded automated decision for the synthetic smoke application.

## Recovery after a reboot

1. Run `make test-env-up` with the intended target. The emulator creates new keys after a restart. Earlier PII can remain unreadable.
2. Review the count of applications with KMS-wrapped PII in the status table. The count includes both current and earlier keys. Startup refuses `TEST_ENV_RESET_PII=1` because the stored key alias cannot prove which rows are stale.
3. Restore the Flink jobs using the commands above and continue with `make test-env-status` and `make test-env-e2e`.

## What the test environment proves

- On the provisioned base, the smoke exercises the target overlay, rendered configuration, Secrets Manager through External Secrets, configured object storage, KMS key wrapping of PII and the flow from submission to one recorded decision.
- The functional behaviour that the load test checks: one decision per application, one readiness event per decision, dead letters only for real failures.
- A recovery run can verify new test submissions after emulator, Flink and Feast recovery.

## Object storage on the lab

The lab runs target eks-oss, where every component is self-managed, so every object store is in-cluster MinIO: models, bundles, the Triton repository, the Feast registry, documents, MLflow, training data and backups. The `shared-endpoints` ConfigMaps keep the MinIO addresses of `platform/config/endpoints`, and each bucket owner has one MinIO key pair (made by `make k8s-model-buckets` and the other provisioning targets, held in `~/crs-lab.env` and `~/crs-serving.env`). The emulator holds only Secrets Manager and KMS here; `put_secrets.py` is run without `--emulator-credentials`, so the S3-style secrets carry the MinIO keys. Target aws-managed is the cloud-native one: its overlays point every object-store key at S3 (the emulator's in test) with the emulator key pair.

An endpoint and a key pair must name the same backend. `InvalidAccessKeyId` from scoring, Triton or the promoter means a MinIO endpoint with the emulator pair or the reverse. The promoter republishes bundles and Triton models from MLflow into the `model-bundles` and `triton-models` buckets of the serving MinIO.

## What it does not prove

- IAM is not enforced by the emulator. IRSA roles, bucket policies and KMS key policies are applied but never evaluated; they are validated on real AWS (P5, Access Analyzer).
- No load tests. Throughput and latency numbers come from the lab load profile and from AWS, not from here.
- KMS data is disposable. Emulator keys do not survive a restart, so PII written under them is lost on purpose. Nothing real is ever stored here.
- Real AWS service limits, networking and costs.

## Lab operations (make/lab.mk)

| Target | What it does |
|---|---|
| `make lab-slim` | Scales to 0 what the decision path does not need: Kafka UI, the MinIO consoles (training, registry, serving), Jaeger and Kibana (the ECK custom resource). The previous replicas are written to ConfigMap `kube-system/lab-slim-state` first; a second run keeps the first record. `LAB_SLIM_KEEP="jaeger kibana"` leaves those running (keep Jaeger while tracing). Never touches the API, scoring, Triton, the promoter, Flink, Kafka, the databases, Redis, the MinIO servers or Feast. Superset runs in Docker and is not affected. |
| `make lab-full` | Reads the ConfigMap, scales each one back to its recorded replicas, deletes the ConfigMap. Nothing recorded means nothing to do. |
| `make lab-status` | Lists the candidates with their current and recorded replicas. |
| `make k8s-ingress-config` | Applies `platform/foundation/ingress-nginx`: `limit-req-status-code` and `limit-conn-status-code` set to 429, so a tripped rate limit answers 429 Too Many Requests instead of the controller default 503. `make k8s-up` runs it. On prod, put the same two keys in the chart values (`controller.config`). |
| `make k8s-triton-lab` | Triton from `platform/ml/triton/overlays/lab` (GPU) or `lab-cpu` (`TRITON_DEVICE=cpu`): memory request 768Mi instead of 2Gi, limit 4Gi, so the pod is schedulable next to the rest of the stack. `make k8s-target-eks-oss ENV=test` applies the same request with a patch after the target overlay, so re-applying the repo no longer leaves Triton Pending. |
| `make lab-emulator-restore` | After a lab reboot the AWS Emulator is empty and has a new CA. Restores what target eks-oss uses from it (see below). `DRY_RUN=1` prints the steps without touching anything. |

### Emulator restore

`scripts/lab/emulator_restore.sh` runs, in order: check the emulator answers; `terraform apply -target=module.kms -target=module.secrets` (the target's own state when `terraform init` works, otherwise a scratch state in a mode-700 temporary directory); render the Terraform outputs; `put_secrets.py --apply` from `.env`, `~/crs-lab.env` and `~/crs-serving.env` (never `--emulator-credentials`: eks-oss keeps objects in MinIO); `emulator-prepare.sh` (CA ConfigMaps, credentials); force an ExternalSecret sync; restart every Deployment that mounts `emulator-ca` or `extra-ca` plus the ESO controller; print a health summary. It is idempotent and prints no secret. PII wrapped by the old KMS keys stays unreadable (see Recovery after a reboot). It does not start Minikube or the emulator and does not touch Flink: use `make test-env-up` for a full bring-up.

## Upgrading an existing operational database to migration 021

A fresh database gets every migration from the db-init ConfigMap. An existing lab database does not: run `OPS_DB_POD=ops-postgres-0 scripts/lab/apply_idempotency_migration.sh` before the app-roles job (which grants on `application_idempotency`) and before rolling loan-api. The script is idempotent and fails if the table is still missing afterwards. The local docker-compose database applies only migrations 001 to 006 by design.
