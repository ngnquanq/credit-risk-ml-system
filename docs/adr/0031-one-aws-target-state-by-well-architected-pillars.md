# ADR-0031: One AWS target state, shaped by the Well-Architected pillars

## Status

Proposed. Awaiting the project owner's approval. Nothing here is built.

If accepted, it replaces the part of [ADR-0020](0020-two-deployment-targets-one-trunk.md) that presents two targets as
alternatives, and absorbs the service list of [ADR-0030](0030-aws-services-added-only-where-the-emulator-shows-behaviour.md), except
Athena and Glue, which no pillar asks for.

## Date

2026-12-12

## Deciders

Project owner (solution architect).

## Serves

- **Outcomes:** one architecture to review, build towards and defend, instead of two overlays compared side by side
- **Epics:** [E9 Security baseline](../02-product/epics.md#e9-security-baseline)
- **Quality attributes:** all six of the AWS Well-Architected Framework

## Context

ADR-0020 describes `eks-oss` (everything on EKS) and `aws-managed` (stateful parts on AWS services). In practice the second
extends the first, and the project owner wants one picture of the destination. The project notebook holds the AWS document
`wellarchitected-framework.pdf` with all six pillars; its answers were checked against the repository and the emulator probes.

## Decision

The destination is the architecture in [aws-target-state.md](../architecture/aws-target-state.md):

- Stateful backbone on AWS services: RDS PostgreSQL, MSK, ElastiCache, S3, KMS, Secrets Manager.
- Open-source components stay on EKS: Keycloak, Debezium, Flink, ClickHouse, Feast, MLflow, Airflow, KServe and Triton.
- Edge in front of the cluster: CloudFront, WAF, ALB.
- Operations and security services added per pillar: CloudWatch, SNS, CloudTrail, GuardDuty, S3 Object Lock, AWS Backup,
  Budgets and cost reports.

Each service carries its pillar, its state in the repository today, and what the emulator showed. Services the emulator cannot
exercise stay in the design, marked as not proven, because the framework requires them (multi-AZ, backups, cost control).

## Consequences

- Reviews can follow the pillars; gaps are visible per pillar.
- The two overlays remain the way to build it, not two products.
- Proofs left for a real AWS session: WAF and ALB forwarding, Multi-AZ failover, Backup restore, cost reports.
- Open: recovery tier, Region, alert channel, cost owner.
