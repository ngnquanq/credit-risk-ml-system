# ADR-0020: Two deployment targets on one trunk

## Status

Proposed. Awaiting the project owner's approval.

## Date

2026-11-28

## Deciders

Project owner (solution architect).

## Serves

- **Outcomes:** a credit decision platform that can run on AWS in two ways, with a fair comparison between them
- **Epics:** [E9 Security baseline](../02-product/epics.md#e9-security-baseline) (key management moves to KMS in both targets)
- **Quality attributes:** portability, operability, maintainability, testability

## Context

The platform runs on Minikube with open-source components. The next step is AWS, and the project also serves as the base for a
comparison (see [the blog outline](../blog/01-two-ways-to-run-a-credit-risk-platform-on-aws-outline.md)). Two ways to run it:

- **Target A, `eks-oss`:** EKS runs every open-source component with the same manifests as Minikube. AWS supplies the VPC, IAM
  and IRSA, EBS, NLB, ECR and KMS; object storage stays in-cluster MinIO (amendment 2026-12-03).
- **Target B, `aws-managed`:** RDS PostgreSQL, MSK, ElastiCache, S3, Secrets Manager and KMS. ClickHouse, Keycloak and Triton
  stay on EKS because AWS has no managed equivalent.

The question is how to keep two targets in git without two copies of the application, and how to keep them from drifting apart.

What the sources say (book, chapter, page as cited in the notebook answer; inference is marked):

- DORA, trunk-based development: teams do better with three or fewer active branches, merge to trunk at least once a day, and
  no code freezes or integration phases. Long-lived branches need larger merges and stabilisation periods.
- Software Engineering at Google, ch. 16, pp. 160-162: a policy that uses development branches as a means to stability is
  "inherently misguided"; merging and retesting across branches developed in isolation is "pure overhead"; development branches
  should be minimal or very short lived.
- Wilson, Machine Learning Engineering in Action, ch. 1 p. 14 and ch. 8 p. 243: a disciplined merge paradigm avoids merge-hell
  and broken code from a bad merge.
- Twelve-Factor App, factor III (config in the environment) and factor X (dev/prod parity). Factor X also says adapters make
  porting to new backing services "relatively painless", but tiny incompatibilities still appear when development and
  production use different backing services, even behind an adapter. All deploys should use the same type and version of each
  backing service.
- Richards and Ford, Fundamentals of Software Architecture, ch. 4 p. 61: portability includes adaptability, installability and
  replaceability.

Inference, not stated by a source: the folder layout below applies the One-Version Rule and monorepo ideas of Software
Engineering at Google to this repository.

Two corrections to the notebook answer, made in the plan and kept here:

- Debezium on RDS PostgreSQL needs the `rds_replication` role (with the `rds.logical_replication` parameter), not `rds_superuser`.
- MSK does not require IAM authentication. It supports TLS, SASL/SCRAM and IAM. The test environment uses SASL/SCRAM
  (works on the emulator, see [aws-emulator-compatibility.md](../03-handoff/aws-emulator-compatibility.md)).

## Decision

We will:

1. **Keep one trunk (`master`) and two target folders, not two long-lived branches.** Short branches per phase are allowed and
   merge when tests pass, within days.
   - `infra/terraform/targets/eks-oss/` and `infra/terraform/targets/aws-managed/` compose shared modules in
     `infra/terraform/modules/`. Each target has `test.tfvars` (provider endpoints point at the emulator) and a prod variable file
     (real AWS).
   - `platform/targets/eks-oss/` and `platform/targets/aws-managed/` hold the Kustomize overlays. Every difference between the
     targets lives in these two trees and in the endpoints ConfigMap rendered from Terraform outputs.
2. **Run the same application images, pinned by digest, in both targets.** Only environment variables change (factor III):
   endpoints, credentials references, TLS settings. No service code branches on the target.
3. **Put each variable backing service behind an adapter with a contract test**, run against the real implementation in each
   target where it can be run (the in-cluster service in A, the emulator or real AWS in B). Factor X says an adapter alone does
   not remove incompatibilities, so the contract test is the check. Adapters from phase P1: `S3` client, `KmsKeyWrapper`, transport
   security settings.
4. **Record every difference between targets and between test and prod** in the
   [compatibility matrix](../03-handoff/aws-emulator-compatibility.md) and [environments.md](../architecture/environments.md).

## Alternatives Considered

| Option | Pros | Cons |
|--------|------|------|
| Two long-lived branches, one per target | each branch is simple to read | Rejected by DORA, Software Engineering at Google ch. 16 and Wilson: diverging copies of application code, double merge and retest cost, drift. A fair comparison needs identical code, which two branches cannot show. |
| Two repositories | hard isolation | Same problems, plus shared modules and contracts need versioning between repositories |
| One target, switches inside application code (`if aws:`) | one overlay | Application code learns about infrastructure; breaks the adapter rule and factor III |
| One trunk, two target folders, same images (chosen) | one version of the application, differences visible in two folders, a diff of the folders is the comparison | Two overlay trees to keep green; contract tests needed; lock-in to AWS names stays inside target B |

## Consequences

### Positive

- One version of every service. A fix lands once and both targets get it.
- The folder diff between targets is the list of what differs, which is also data for the blog.
- Same digests in both targets make the load comparison valid (identical application, identical workload).

### Negative

- Two Terraform targets and two overlay trees must stay green in CI; the cost is real for one maintainer.
- Contract tests cost time to write and cannot cover what the emulator does not implement.
- Factor X is not fully met: test and prod use different backing implementations for some services (see ADR-0021). We accept it
  and name the gap instead of hiding it.

### Risks

- A target folder grows application logic over time. Mitigation: review rule that target folders hold configuration only.
- A contract test passes on the emulator and fails on real AWS (RDS logical replication, ElastiCache Lua, IAM). Mitigation: the
  real-AWS pre-prod run in ADR-0021.

## Compliance

- Image references in both targets are digests of the same build (checked by the target kustomize tests).
- `terraform fmt -check` and `validate` pass for both targets; `kubectl kustomize` renders both overlays in CI.
- Contract tests for the S3 and KMS adapters run in unit or integration suites and against the emulator in the test environment.
- No git branch other than short-lived phase branches exists beyond a few days.

## Amendment 2026-12-03: object storage follows the target

Decided by the project owner. Target A, `eks-oss`, is the self-managed one: every component runs in the cluster, so all object storage (models, bundles, the Triton repository, the Feast registry, documents, MLflow, training data, Flink state and backups) is in-cluster MinIO, on the lab and on EKS. It uses AWS only for what has no in-cluster equivalent here: KMS, Secrets Manager, IAM and ECR. Target B, `aws-managed`, is the cloud-native one and uses S3 (the emulator's in test, with the emulator key pair). The Terraform of target A creates no bucket and the renderer of target A writes no S3 endpoint; the S3 parts are rendered only for target B. Earlier text in this ADR and in ADR-0021 that puts S3 under target A is superseded by this amendment. A test fails if an `eks-oss` overlay names an emulator or S3 endpoint for object storage, or if an `aws-managed` overlay does not.

## Notes

Source citations come from the project notebook answer. Page numbers are as the notebook gave them; the inference about folder
layout is the author's and has no direct passage.
