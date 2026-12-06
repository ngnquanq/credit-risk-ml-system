# Platform, deployment and operations

## Deployment targets

Terraform defines target infrastructure and Kustomize selects workload configuration. The lab uses Minikube; production targets define EKS layouts. Managed and self-operated dependencies differ behind the same application contracts. Treat production overlays as configuration evidence.

[Source or evidence](../environments.md)

## Lab object storage

The active eks-oss lab uses in-cluster MinIO for artifacts and documents. The AWS Emulator supplies selected APIs. Switching the target changes endpoints and credentials together; validate runtime topology from the applied target.

[Source or evidence](../../03-handoff/test-env-runbook.md)

## Observability

Prometheus and Grafana surface rates, lag and latency. Elasticsearch and Kibana support log investigation. Tracing provides correlation when instruments and exporters cover the full path. Losing telemetry reduces diagnosability while application effects depend on the failing workload.

[Source or evidence](../../../platform/foundation/observability)

## Release, restore and scaling

CI validates code and manifests. Bootstrap, recovery and smoke procedures verify interdependent workloads. A successful API load test alone leaves downstream backlog and time-to-decision open. Validate capacity per target and configuration.

[Source or evidence](../../03-handoff/delivery-reconciliation.md)

## Where to look first

If intake works but decisions stall, compare Kafka lag, readiness counts and recorder health. If decisions are durable but dashboards lag, inspect the reporting DAG. A missing trace establishes an evidence gap. Confirm the transactional result in the system of record. [Runbooks](../../runbooks/README.md)

## Trace a configuration value to a workload

Follow the selected [Terraform target](../../../infra/terraform/targets) to its infrastructure outputs. Read the corresponding [Kustomize target](../../../platform/targets) to determine which endpoints and patches reach workloads. Shared addresses and image references live under [platform config](../../../platform/config). Service manifests show whether each value arrives as environment, a mounted file or a Secret reference. This separation supports common application images across targets while allowing the storage, broker or authentication implementation to change.

For an outage, verify the target and effective configuration first. An emulator control-plane object can exist while the application still uses in-cluster PostgreSQL or Redis. Next check the owning service and downstream effect. A healthy dashboard endpoint alone gives little evidence about freshness or correct data-plane routing.

[Component guide](README.md)
