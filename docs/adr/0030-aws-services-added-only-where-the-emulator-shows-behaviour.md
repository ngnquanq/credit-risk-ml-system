# ADR-0030: Add AWS services only where the emulator shows their behaviour

## Status

Proposed. Awaiting the project owner's approval. Nothing here is built.

## Date

2026-12-11

## Deciders

Project owner (solution architect).

## Serves

- **Outcomes:** known gaps of the AWS targets (edge protection, alert delivery, audit immutability, cloud logs) get a design
  that can be exercised without an AWS bill
- **Epics:** [E9 Security baseline](../02-product/epics.md#e9-security-baseline)
- **Quality attributes:** security, testability, cost

## Context

The `aws-managed` target uses EKS, RDS, MSK, ElastiCache, S3, KMS, Secrets Manager and ECR. The owner wants more of AWS used,
limited to what the emulator can test ([ADR-0021](0021-environments-dev-test-on-aws-emulator-prod-on-aws.md)). Behaviour was
probed: [section 10 of the compatibility notes](../03-handoff/aws-emulator-compatibility.md#10-edge-operations-and-analytics-services-probe-of-2026-12-11).

## Decision

| Order | Add | Closes | Provable on the emulator |
|---|---|---|---|
| 1 | SNS topic as the Alertmanager receiver | Alerts reach nobody | Delivery |
| 2 | S3 Object Lock bucket for audit chain anchors | Audit has no immutable copy | Delete is refused |
| 3 | CloudWatch Logs and alarms, CloudTrail | No application logs or audit trail of AWS calls on cloud | Query, alarm, history |
| 4 | WAF with an ALB in front of the portals | Edge has only nginx rate limits | Rules only; forwarding is proved on real AWS |
| 5 | Glue and Athena over exported marts | Ad hoc analysis competes with the online warehouse | Query results |

API Gateway is added only if a client outside the platform has to call the Loan API. The portals call it inside the cluster,
so without such a client the better change is to remove the public `/api/v1` route.

ClickHouse stays on EKS. The online path queries it per application, and 16 of the 18 dbt models use ClickHouse syntax.

## Not chosen

| Service | Reason |
|---|---|
| SageMaker (training, endpoints) | The emulator only simulates jobs. Reconsider with a real AWS session |
| Redshift | Not suited to the online lookups; the SQL would be rewritten |
| ClickHouse Cloud | Outside AWS and outside the emulator |
| GuardDuty, Managed Grafana, chat integrations | No behaviour to observe locally |
| Cognito, Aurora, MWAA | Replace parts that work without closing a gap |

## Consequences

- WAF and ALB stay unproven as the real path until a production session.
- SNS delivers to a queue in the test environment; who is paged is still the owner's choice.
- Athena needs an export job for the marts, which does not exist.
