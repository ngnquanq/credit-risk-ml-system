# Flink restore after a reboot

**Notice.** `flink list` on the JobManager shows no RUNNING job (after `minikube stop`, a node reboot or a JobManager restart). The JobManager
has no high-availability store, so the job graph is gone; the state is not, because the jobs checkpoint to MinIO.

**What already happens.** With the checkpoint overlay applied (`make k8s-flink-state-secret k8s-flink-checkpoints`), both jobs
(`cdc-application-etl`, `bureau-aggregation-etl`) write an exactly-once checkpoint every 60 s to
`s3://flink-state/checkpoints/<job>/<job id>/chk-N` on `flink-state-minio` (a PersistentVolumeClaim), retain it when the job is
cancelled and keep the last three. The Kafka sinks are `upsert-kafka` (written by key), so records replayed after the restore overwrite
the same keys: the output is effectively once; state and source offsets are exactly once.

**Do.**
1. Wait for the cluster: `kubectl -n data-services get pods -l app=flink-jobmanager` and `flink-state-minio` Ready (the PVC keeps the checkpoints).
2. Delete the finished submit Jobs, then resubmit: `kubectl -n data-services delete job flink-submit-pii flink-submit-bureau --ignore-not-found`
   and `make k8s-flink-checkpoints`. Each submit Job lists the newest retained checkpoint of its job (`latest_checkpoint.py`) and runs
   `flink run -s <path>`; with none it starts fresh and says so. A listing error stops the Job (it retries) instead of starting fresh.
3. Look at the log: `kubectl -n data-services logs job/flink-submit-pii` shows `Restoring from s3://flink-state/checkpoints/...`.

**Confirm.** `flink list` shows both jobs RUNNING; the JobManager UI shows "Restored" with the checkpoint id; consumer lag on
`hc.applications.public.loan_applications` returns to zero without a full replay (a replay would push lag into the hundreds of thousands).

**Not covered.** A job that never ran with checkpoints has none to restore: it starts per `FLINK_SCAN_STARTUP_MODE` (earliest unless set to
`latest-offset`). Old checkpoints of earlier job ids are not removed automatically: delete directories older than the newest with the MinIO
console or `mc rm --recursive`. The lab proof of a restore after a reboot is a lab run, not repo work (ADR-0007 asks for it).
