# AWS target state, by Well-Architected pillar

One architecture on AWS, not one per deployment target. It was built by asking the project notebook about the AWS
Well-Architected Framework (source in the notebook: `wellarchitected-framework.pdf`, the AWS document, all six pillars) and
checking each answer against what the repository has. Decision record: [ADR-0031](../adr/0031-one-aws-target-state-by-well-architected-pillars.md).
Diagram: the "Target state (AWS)" tab of the C4 review page.

Columns: **Today** is what Terraform or the manifests already do. **Emulator** is the result of probing the AWS Emulator
([compatibility notes, section 10](../03-handoff/aws-emulator-compatibility.md)): *works* means behaviour was seen,
*simulated* means the API answers without doing the work, *not probed* means nobody checked.

## Operational excellence

| Decision | AWS service | Today | Emulator |
|---|---|---|---|
| Infrastructure as code, small reversible releases | Terraform, ECR, RDS blue/green | Terraform modules; deploys are `make` targets run by hand | n/a |
| One telemetry path for metrics, logs, traces | CloudWatch Logs and alarms, Managed Prometheus and Grafana, OpenTelemetry | Prometheus, Grafana, Elasticsearch, Jaeger only on the lab; cloud overlays configure none | CloudWatch works; Managed Prometheus not probed |
| Alerts that reach a person, tied to a runbook | SNS, EventBridge | Alertmanager posts to one Discord channel through `drift-receiver` when a webhook is set, otherwise it ends in a log; runbooks exist in `docs/runbooks`. Discord is the lab and project path; SNS is the AWS design path | SNS and alarm to SNS work up to a queue; delivery to a person is not testable on the emulator |
| Tags and an operational readiness review before go-live | `default_tags`, Config, Well-Architected Tool | `default_tags` set; no review done | Config not probed |

## Security

| Decision | AWS service | Today | Emulator |
|---|---|---|---|
| Short-lived identity per workload, no static keys | IRSA (or Pod Identity), IAM | IRSA roles per service | partial: trust policy is evaluated, IAM is not enforced |
| Secrets and keys under customer control, rotated | Secrets Manager, KMS customer keys, ACM | all three in use; key rotation on | works (KMS, Secrets Manager) |
| Layers at the edge and the network | CloudFront, WAF, ALB, VPC endpoints, network policies | private subnets, flow logs, rate limit in nginx; no WAF, no endpoints | WAF and ALB rules work; forwarding does not; endpoints not probed |
| Detect, and keep audit where an intruder cannot delete it | CloudTrail, GuardDuty, S3 Object Lock, ECR scan and Inspector | ECR scan on push; audit chain only in the database | CloudTrail and Object Lock work; GuardDuty shows no behaviour |

## Reliability

| Decision | AWS service | Today | Emulator |
|---|---|---|---|
| Survive the loss of one AZ | EKS node groups over 3 AZs, RDS Multi-AZ, MSK 3 brokers, ElastiCache replicas | RDS `multi_az` true, ElastiCache failover with 2 or more nodes, MSK 3 brokers in prod | control plane only; MSK data plane works with 1 broker |
| Degrade to manual review instead of cascading | MSK topics and dead letters, timeouts | scoring falls back to `manual_review`; dead-letter topics exist | n/a |
| Immutable backups and restore drills | AWS Backup with Vault Lock, RDS PITR, Fault Injection Service | RDS backups on; restore drill script exists on the lab; no Backup vault | not probed |
| Room in service quotas for failover | Service Quotas | none checked | not probed |

## Performance efficiency

| Decision | AWS service | Today | Emulator |
|---|---|---|---|
| Right store per access pattern | ElastiCache (features), RDS, MSK, S3 | all four in use | control plane only for RDS and ElastiCache |
| Compute matched to load, scaled automatically | EKS with Karpenter, GPU node group, KEDA | managed node groups (m6i, r6i, g5 at 0 to 1), KEDA on Kafka lag, HPA | n/a |
| Terminate TLS near the user | CloudFront, ALB | NLB then nginx | not probed |
| Measure tail latency under load | CloudWatch percentiles, load test | measured 100 requests/s on 3 replicas | n/a |

## Cost optimization

| Decision | AWS service | Today | Emulator |
|---|---|---|---|
| Commitments for the steady base, Spot for batch | Savings Plans, Reserved Instances, Spot through Karpenter | on-demand only | n/a |
| Cost per scored application | Cost Categories, Data Exports with EKS split allocation, Budgets, Anomaly Detection | tags only | not probed |
| Data lifecycle | S3 lifecycle, log retention | lifecycle rules on buckets, 365 day log retention | S3 works |
| Managed services over self-run | RDS, MSK, ElastiCache | already so; Keycloak, Debezium, Flink, ClickHouse, Feast, MLflow, Airflow stay on EKS | n/a |

## Sustainability

| Decision | AWS service | Today | Emulator |
|---|---|---|---|
| Efficient processors | Graviton for general workloads | x86 only | n/a |
| Release idle capacity | Karpenter consolidation, GPU nodes that scale to zero | GPU group already scales to 0 | n/a |
| Move data to cheaper tiers, delete what is dead | S3 lifecycle and Intelligent-Tiering | lifecycle rules exist | works |
| Keep data and compute in one Region | one Region | one Region | n/a |

## Trade-offs the source names

Security and operational excellence are not traded away; the others are met at the lowest cost that holds them.

- Security against cost: inspecting all traffic through Transit Gateway and Network Firewall adds per-GB cost; customer keys
  add cost and work over AWS-managed keys. We keep customer keys, skip the firewall.
- Security against performance: mTLS and field encryption add milliseconds at p99; end TLS at the load balancer.
- Reliability against cost: spare capacity in three AZs costs money all year; the disaster recovery tier (backup and restore,
  pilot light, warm standby, active-active) is a business decision not yet made.
- Performance against cost: the Feast cache adds a monthly bill and invalidation work.
- Cost and sustainability agree: right-sizing and scaling batch to zero help both.

## What the notebook suggested and we did not take

| Suggestion | Why not |
|---|---|
| CloudFormation, CodePipeline, CodeDeploy | The repo uses Terraform and GitHub Actions; the principle (code, small releases) holds |
| Cognito instead of Keycloak | Keycloak is decided (ADR-0012); staff MFA and realms depend on it |
| SQS dead letters | Dead letters are Kafka topics already |
| Transit Gateway and Network Firewall | One VPC; cost without a second network to join |
| Inferentia, AWS Batch for Flink | Triton serves FIL models on GPU; Flink is a long-running job, not a batch job |
| Graviton everywhere | Needs multi-architecture images for every service and Triton; kept as an option, not a commitment |

The notebook also marked as its own inference that the open-source components stay on EKS node groups with state in the
managed services.

## Not decided here

The recovery tier (RPO and RTO), the Region, the alert channel, and who owns the cost report.
