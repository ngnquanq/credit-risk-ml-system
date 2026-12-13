# Flink startup and recovery

The decision path needs CDC application ETL and bureau aggregation ETL. A JobManager restart can lose the running job graphs. The Kubernetes submit Jobs are one-off launchers, so a completed launcher can remain even when its Flink job is gone.

In the test environment, `make test-env-flink-recover TARGET=eks-oss|aws-managed` performs the recovery described below with the repository checkpoint target; the manual steps are for other environments and for choosing a policy yourself.

## Verify both jobs

Run the JobManager REST check before smoke, after reboot and after any resubmission.

```bash
kubectl -n data-services exec deploy/flink-jobmanager -- \
  curl -fsS --max-time 5 http://localhost:8081/jobs/overview
```

On the aws-managed target the job names carry the suffix `-aws-managed` (for example `cdc-application-etl-aws-managed`); on eks-oss they are `cdc-application-etl` and `bureau-aggregation-etl`.

A failed command or invalid response means the JobManager could not be queried. Check JobManager rollout, pod logs and connectivity before resubmitting. A successful response with missing or non-running jobs means the JobManager is reachable and the stream is incomplete. Check the `name` and `state` of each entry. Look for one `RUNNING` job each for CDC application ETL (SQL sink `application_features`) and bureau aggregation ETL (SQL sink `external_features`). Flink can display SQL-generated names containing those sinks. The Kubernetes launchers `flink-submit-pii` and `flink-submit-bureau` and their logs identify the corresponding submissions. Two arbitrary running jobs or two completed launchers are insufficient.

## Choose the recovery policy

Confirm the kubectl context, active target and broker first. Pause submissions during recovery. Check for active or restarting jobs before replacing launchers. Deleting a launcher does not cancel its Flink job. Recover only the missing job if the other is healthy.

| Policy | Use when | Effect on pending applications |
|---|---|---|
| Fresh disposable run with `earliest-offset` | Starting with an empty broker or deliberately replaying retained test data without state | Reads all retained input, including pending applications still in Kafka. Existing data can reappear downstream. |
| Checkpoint restore | Recovering the same jobs and broker with durable checkpoints | Restores state and source offsets and resumes pending input after the checkpoint. Events processed since the checkpoint can replay. |
| Intentional reset without state | No usable checkpoint and the operator has approved the offset choice | `earliest-offset` replays retained data. `group-offsets` starts at the selected broker's committed offsets, or earliest if none exist. `latest-offset` skips input already in Kafka, including pending applications. Reconcile those applications separately before discarding the backlog. |

### Fresh disposable run

For the in-cluster broker (`eks-oss` lab/test), the base installer applies both submit Jobs and uses `earliest-offset` on a fresh configuration.

```bash
make k8s-streaming
```

For `aws-managed` test, wait until the managed overlay has switched the Kafka clients and created the emulator MSK topics. Build the Flink image in the selected Minikube profile and apply the managed test Flink overlay so the Jobs get that broker, TLS CA and SCRAM settings. Use this first-submission procedure on a disposable broker with no prior active jobs.

```bash
make build-flink
kubectl kustomize --load-restrictor LoadRestrictionsNone platform/targets/aws-managed/flink/test | kubectl apply -f -
```

The managed test overlay keeps checkpoints on the test cluster MinIO (`services/stream-features/overlays/checkpoints-minio`). Checkpoints and group offsets from the in-cluster broker do not transfer when switching to the emulator MSK broker, so start the jobs without state after a broker switch. Check both jobs before opening the smoke window.

### Restore from MinIO checkpoints

Use this for an `eks-oss` lab with the in-cluster MinIO checkpoint overlay and both jobs previously writing checkpoints. The overlay retains the last three checkpoints per job, with a 60-second checkpoint interval by default. Preserve the MinIO PVC and access credentials. Verify there is a retained checkpoint for each job you intend to restore. With no checkpoint the launcher logs a fresh start and uses the configured Kafka startup mode. A checkpoint listing error fails the launcher.

When both jobs are absent after a reboot, confirm `deploy/flink-jobmanager`, `deploy/flink-taskmanager` and `deploy/flink-state-minio` in `data-services` are ready. Recreate the submit Jobs using the checkpoint overlay.

```bash
kubectl -n data-services delete job flink-submit-pii flink-submit-bureau --ignore-not-found
make k8s-flink-checkpoints
kubectl -n data-services logs job/flink-submit-pii
kubectl -n data-services logs job/flink-submit-bureau
```

For a single missing job, delete only its launcher before reapplying the same overlay. Confirm the affected launcher logged `Restoring from s3://flink-state/checkpoints/...`, then verify both job names and check that broker lag drains. The keyed upsert sinks overwrite repeated keys when events replay.

### Reset offsets deliberately in test

Use this when running the base submit Jobs against an already configured test broker without a checkpoint restore. On managed test, first confirm that the managed Flink overlay applied and its broker, CA and SCRAM configuration are active. Use the [restore procedure](#restore-from-minio-checkpoints) when recovering a checkpointed run.

After checking for active jobs and recording the offset choice and pending applications, set `startup_mode` to one of `earliest-offset`, `group-offsets` or `latest-offset`. The example requires the operator to set it before running. Recreate only the needed submit Jobs. For both jobs:

```bash
(
  set -e
  case "${startup_mode:-}" in
    earliest-offset|group-offsets|latest-offset) ;;
    *) printf '%s\n' 'Choose and set startup_mode before resubmitting.' >&2; exit 2 ;;
  esac
  kubectl -n data-services patch configmap flink-config --type=merge \
    -p "{\"data\":{\"FLINK_SCAN_STARTUP_MODE\":\"$startup_mode\"}}"
  kubectl -n data-services delete job flink-submit-pii flink-submit-bureau --ignore-not-found
  kubectl create -f services/stream-features/deploy/02-flink-submit-cdc.yaml \
    -f services/stream-features/deploy/03-flink-submit-bureau.yaml
)
```

The replacement Jobs read the existing target's endpoint and Kafka configuration. Verify both jobs are running before resuming submissions. Record any intentional backlog discard with the smoke evidence.
