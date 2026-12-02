# Monitoring data is stale or missing

**Notice.** `ModelMonitoringReportStale` (no successful push to the Pushgateway for 30 hours) or `KafkaExporterDown` (no Kafka metrics). While either is on, the drift, dead-letter and timeout alerts cannot fire, so treat it as a blind spot, not as health.

**Do.**
1. Report stale: `kubectl -n kserve get cronjob,job` (see `make k8s-model-monitoring`), read the last job log. Common causes: bundle not loadable, ClickHouse or Postgres unreachable, Pushgateway down (`kubectl -n monitoring get pods | grep pushgateway`).
2. Exporter down: `kubectl -n data-services get deploy kafka-exporter`; redeploy with `make k8s-kafka-exporter`. Check the broker with [Kafka broker lost](kafka-broker-lost.md).
3. Re-run the monitoring job by hand once the cause is fixed.

**Confirm.** `push_time_seconds{job="model_monitoring"}` is recent and `kafka_brokers` is above 0.
