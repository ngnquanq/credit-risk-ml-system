# ADR-0021: Dev and test on the AWS Emulator, prod on real AWS

## Status

Proposed. Awaiting the project owner's approval.

## Date

2026-11-28

## Deciders

Project owner (solution architect).

## Serves

- **Outcomes:** the two AWS targets of [ADR-0020](0020-two-deployment-targets-one-trunk.md) can be developed and tested without a
  continuous AWS bill, and the comparison uses real AWS
- **Epics:** [E9 Security baseline](../02-product/epics.md#e9-security-baseline)
- **Quality attributes:** testability, cost, security (honest limits of the test environment)

## Context

There is one lab machine. The project owner develops on it directly, so development and test are the same environment. Real AWS
costs money and is switched on per session.

The AWS Emulator (v1.0.757, free, no account, state in memory) was probed in phase P0. Full results:
[aws-emulator-compatibility.md](../03-handoff/aws-emulator-compatibility.md). In short, it is a control-plane-faithful emulator
with partial data planes. It does not enforce IAM, KMS key policy or bucket policy, keeps everything in memory, and is not for
load tests.

Twelve-Factor X asks for the same backing services in every deploy. With one machine and a budget that is not possible for all
services, so the gap must be explicit.

## Decision

We will use two environments:

- **dev = test:** one lab machine. Minikube plays the part of EKS for both targets. The emulator runs as a container on the
  Minikube docker network (fixed IP, bound to that address only). `make test-env-up` brings it up.
- **prod:** real AWS, created on demand for a session (apply, run, measure, destroy). Targets A and B are each run.

What each environment proves and what it does not:

| | Proves | Does not prove |
|---|---|---|
| dev/test (emulator) | Terraform modules apply and a second plan is clean; S3, KMS (encrypt, decrypt, encryption context, rotation), Secrets Manager, MSK SASL/SCRAM with one broker work with the real clients; application and adapter behaviour; manifests render and run | IAM and KMS key policy, bucket policy, IRSA least privilege; MSK with 2 or 3 brokers; RDS logical replication and the Debezium snapshot; ElastiCache hashes, Lua and DB index above 0; ECR push; Flink checkpoints with exactly-once sink; any performance or load figure |
| prod (real AWS) | Everything above, plus IAM, cost, multi-AZ behaviour, failure and recovery, load | Nothing is proven for other accounts, regions or longer periods than the session |

Deviations per target in test, from the P0 matrix:

- **A, `eks-oss`:** emulator S3, KMS and Secrets Manager; in-cluster PostgreSQL, Kafka, Redis, ClickHouse, Keycloak and Triton.
  Images are loaded into the Minikube daemon (ECR push is unsupported). Triton needs an init container that appends the emulator
  CA, because aws-sdk-cpp ignores `AWS_CA_BUNDLE`. IRSA is replaced by static credentials until an OIDC issuer the emulator trusts
  exists. Every client that presigns pins `s3v4`.
- **B, `aws-managed`:** emulator S3, KMS, Secrets Manager and MSK (one broker, test tfvars only; prod uses 2 or 3). RDS and
  ElastiCache exist as Terraform control plane only, and workloads use in-cluster PostgreSQL (CloudNativePG) and Redis. The
  recorded gaps are: the `rds_replication` grant path and Debezium, `sslmode=require`, Redis DB 1 (`FEAST_COORDINATION_DB`), Lua
  scripts (`ReadinessCoordinator`), the Feast hash layout, and Redis TLS and AUTH. The ElastiCache module needs
  `ignore_changes = [port]` in test. External Secrets Operator needs controller env vars for endpoint and CA in the test overlay.

Handling of personal data and keys in test:

- Emulator KMS keeps no keys across a restart, and importing the same key material does not restore the key id, so ciphertext
  from before a restart cannot be decrypted (P0 finding). PII test data written under emulator KMS is **disposable**.
  `make test-env-up` wipes it when it detects a fresh emulator, or the PII path uses `LocalKeyring` and `KmsKeyWrapper` is used in
  contract tests and in e2e runs that create and read their own data within one emulator lifetime.
- Never copy real or production-like personal data into the test environment.
- The stored `key_id` stays a short alias (`kms1`), not the KMS key id.

IAM verification, since the emulator cannot enforce it:

- Statically: `checkov` on Terraform (target A currently 0 failed, skips justified inline), and policy review in code.
- Dynamically: a short pre-prod run on real AWS that applies the roles, then runs IAM Access Analyzer `validate-policy` on every
  policy and exercises each service's allowed and denied calls. This is the first step of the prod session.

## Alternatives Considered

| Option | Pros | Cons |
|--------|------|------|
| Real AWS for dev and test | full fidelity | continuous cost, slow loop for one person, risk of leftover resources |
| LocalStack-style emulator with a paid tier | broader coverage claimed | not evaluated; the AWS Emulator is free, needs no account and was probed in P0 |
| Minikube only, with MinIO and no AWS API | no new component | Terraform, KMS, Secrets Manager and the S3 adapter would never run before prod |
| Emulator for dev and test, real AWS on demand for prod (chosen) | cheap fast loop, honest limits, prod only when money is spent | gaps listed above must be closed by the prod session |

## Consequences

### Positive

- Terraform, adapters and manifests are exercised on every change without a bill.
- The limits are written down, so a green test is not read as proof of IAM or of performance.

### Negative

- The test environment diverges from prod on RDS, ElastiCache, MSK broker count, and IAM. Factor X is only partly met.
- PII test data is lost at emulator restart.
- Emulator versions change several times a day; the build pins v1.0.757 and verifies the package signature.

### Risks

- The first prod session finds problems the emulator hid (IAM denials, Debezium on RDS, Redis Lua on ElastiCache). Budget for a
  first session that is for fixing, not measuring.
- Load figures from the lab are not comparable with AWS. The blog uses only prod runs for the comparison.

## Compliance

- `make test-env-up` output lists the emulator version and any service running as control plane only.
- The emulator image build verifies the package signature (fingerprint in the P0 document).
- The pre-prod checklist requires the Access Analyzer run before any load run is accepted.
- [environments.md](../architecture/environments.md) matches the P0 matrix.

## Notes

IAM and KMS policy enforcement is "not tested" in P0 because the emulator documents that it does not execute policies.

Amendment 2026-12-03 (decided by the project owner): the emulator provides AWS APIs only where the target uses them. Target eks-oss (every component self-managed) keeps all object storage in in-cluster MinIO, also in dev and test on the lab; the emulator there serves Secrets Manager and KMS. Target aws-managed (cloud-native) uses S3, the emulator's in test. Where this ADR says the emulator's S3 for target A (`eks-oss`), read MinIO. See [ADR-0020](0020-two-deployment-targets-one-trunk.md) and the [test environment runbook](../03-handoff/test-env-runbook.md#object-storage-on-the-lab).
