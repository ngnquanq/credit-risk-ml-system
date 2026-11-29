# Environments

Two environments, two AWS targets. Decisions: [ADR-0020](../adr/0020-two-deployment-targets-one-trunk.md) and
[ADR-0021](../adr/0021-environments-dev-test-on-aws-emulator-prod-on-aws.md). Source of the test-environment details:
[aws-emulator-compatibility.md](../03-handoff/aws-emulator-compatibility.md).

- **`ENV=test` (lab):** one machine, Minikube as the cluster, AWS Emulator v1.0.757 as the AWS API. Development and test are the same environment. The lab entry point defaults to `TARGET=eks-oss`.
- **`ENV=prod`, target A (`eks-oss`):** real AWS, EKS runs the open-source components.
- **`ENV=prod`, target B (`aws-managed`):** real AWS, managed data services with ClickHouse, Keycloak and Triton on EKS.

Specify both the target and `ENV` in deployment instructions and validation records. See the [delivery evidence audit](../03-handoff/delivery-reconciliation.md) for examples and acceptance scope.

"In-cluster" means a pod in the same cluster, as on Minikube today. "Control plane only" means Terraform creates the resource on
the emulator but workloads do not use it.

## Component matrix

| Component | dev/test (lab), target A | dev/test (lab), target B | prod A `eks-oss` | prod B `aws-managed` |
|---|---|---|---|---|
| Kubernetes | Minikube (EKS object exists in the emulator, runs no pods) | Minikube | EKS | EKS |
| Object storage | emulator S3 | emulator S3 | S3 | S3 |
| Encryption keys (PII KEK, bucket SSE) | emulator KMS (keys lost on restart) | emulator KMS | KMS with rotation | KMS with rotation |
| Secrets | emulator Secrets Manager, read by External Secrets Operator | same | Secrets Manager, External Secrets Operator, IRSA | same |
| Relational database | in-cluster PostgreSQL | in-cluster PostgreSQL; RDS control plane only | PostgreSQL in cluster (CloudNativePG, EBS gp3) | RDS PostgreSQL, `rds.logical_replication=1`, role `rds_replication` for Debezium |
| Event streaming | in-cluster Kafka | emulator MSK, 1 broker, SASL/SCRAM | Kafka in cluster | MSK, 2 or 3 brokers, TLS and SASL/SCRAM |
| Redis (Feast online store, coordination) | in-cluster Redis (AOF on a PVC) | in-cluster Redis; ElastiCache control plane only | in-cluster Redis | ElastiCache for Redis 7.1 |
| Data warehouse | in-cluster ClickHouse | in-cluster ClickHouse | ClickHouse on EKS | ClickHouse on EKS |
| Identity | in-cluster Keycloak | in-cluster Keycloak | Keycloak on EKS | Keycloak on EKS |
| Model serving | Triton in cluster, model repository on emulator S3 (CA init container) | same | Triton on EKS, repository on S3 | same |
| Stream processing | Flink in cluster | Flink in cluster | Flink on EKS | Flink on EKS (managed Flink is the optional step B2) |
| Container images | loaded into the Minikube daemon | same | ECR (immutable tags, scan on push) | ECR |
| Workload identity | static emulator credentials (no OIDC issuer yet) | same | IRSA | IRSA |
| TLS and certificates | cert-manager internal CA | same | cert-manager internal CA (ADR-0022) | same, plus TLS to managed services |
| Load tests | not valid on the emulator | not valid | yes, identical profile | yes, identical profile |

Application images are the same digests in every column.

## What the lab cannot show

IAM and KMS key policy enforcement, bucket policy, MSK with more than one broker, RDS logical replication and the Debezium
snapshot, ElastiCache hash and Lua commands and DB index above 0, ECR push, performance. These are checked statically (checkov),
by the pre-prod run on real AWS (IAM Access Analyzer `validate-policy`), and by the prod sessions.

## Bring the test environment up

Run `make test-env-up TARGET=eks-oss ENV=test` for the default lab path. See the [lab runbook](../03-handoff/test-env-runbook.md) for prerequisites and E2E checks. The emulator loses its KMS keys on restart, so use disposable test data.
