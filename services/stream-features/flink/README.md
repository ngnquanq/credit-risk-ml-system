Flink jobs
==========

PyFlink Table API jobs of the `stream-features` service. They run on the Flink cluster in `services/stream-features/deploy/`.

- `jobs/cdc_application_etl.py`: reads Debezium CDC events from `loan_applications` and writes the non-PII feature subset to `hc.application_features`.
- `jobs/bureau_aggregation_etl.py`: reads `hc.application_ext_raw` and writes the aggregated bureau features to `hc.application_ext`.

Environment variables of the CDC job
- `KAFKA_BOOTSTRAP_SERVERS` (default: `localhost:9092`)
- `CDC_SOURCE_TOPIC` (default: `hc.applications.public.loan_applications`)
- `SINK_TOPIC_FEATURES` (default: `hc.application_features`)

Run in the cluster
1) `make k8s-streaming` (builds the Flink image, creates topics, deploys the cluster).
2) The job submissions are the manifests `02-flink-submit-cdc.yaml` and `03-flink-submit-bureau.yaml` in `services/stream-features/deploy/`. Jobs run without checkpoints unless `FLINK_CHECKPOINT_DIR` is set (`jobs/checkpointing.py`; the overlay `services/stream-features/overlays/checkpoints-minio` sets it and restores from the newest checkpoint, `docs/runbooks/flink-restore.md`). Without that overlay they must be resubmitted after a lab reboot (see "Flink is a user step" in the [test-env runbook](../../../docs/03-handoff/test-env-runbook.md)).

Run locally (example, needs `pyflink` and the Kafka SQL connector jar in `FLINK_SQL_CONNECTOR_KAFKA_JAR`)
`python services/stream-features/flink/jobs/cdc_application_etl.py`
