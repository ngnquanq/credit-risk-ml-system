# Lab observability

Run `make k8s-observability` to install the lab backends:

- Prometheus and Grafana for Kubernetes and application metrics (`monitoring` namespace).
- Jaeger all-in-one for OpenTelemetry traces (`observability` namespace).
- Filebeat, Elasticsearch and Kibana for container stdout logs (`logging` namespace).
- Alert rules, `kafka-exporter` and routing by `owner` and `tier` (`make k8s-alerting`). Alerts end in the log of
  `drift-receiver` in `monitoring`; no channel outside the cluster is configured, so nobody is paged.

The Filebeat Beat resource references the in-namespace Elasticsearch custom resource through
`elasticsearchRef`, allowing ECK to supply its service URL and credentials. Its container input
decodes JSON application fields under `crs` and keeps plain-text logs in `message`.

The loan API, enrichment consumers, decision recorder and scoring service export
OTLP/gRPC spans to Jaeger at
`jaeger-collector-nodeport.observability.svc.cluster.local:4317`. Jaeger stores traces in memory in
this lab configuration, so trace history is cleared when its pod restarts. Access its UI at
`http://localhost:30686` on Minikube.

The scoring service exposes Prometheus metrics at `/metrics`; its existing PodMonitor scrapes them.
Kubernetes, container and Kafka metrics cover the API and consumers. The drift job
publishes through Pushgateway when deployed with `make k8s-model-monitoring`. The EKS OSS overlays use the
base CronJob and require an environment-specific telemetry backend and receiver.

ClickHouse initialization currently creates `otel_logs` and `otel_traces` tables, but no collector
or exporter writes to them. This setup uses Jaeger as the active trace backend and does not create a
second OTLP ingestion pipeline.

The heavyweight Elasticsearch/Kibana components can remain pending on smaller Minikube profiles;
Prometheus and Jaeger do not depend on them.

## Lab verification

Submit a synthetic application through the normal portal flow. In Jaeger, look for API,
enrichment, inference and recorder traces around that time. Kafka hops can start separate
traces if they lack W3C context. Use the application identifier in structured logs to
follow the decision across those hops.

In Kibana, select the Filebeat data view and search for `crs.trace_id: "<trace-id>"`.
In Prometheus, confirm the scoring and Triton targets are up. For the daily report and
drift alert queries, see the [model-serving guide](../../../docs/architecture/model-serving.md#monitoring).
