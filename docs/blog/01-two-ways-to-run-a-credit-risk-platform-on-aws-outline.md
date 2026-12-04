# Two ways to run a credit risk platform on AWS: outline

Status: outline. The prod measurements are pending. Decisions behind the setup:
[ADR-0020](../adr/0020-two-deployment-targets-one-trunk.md), [ADR-0021](../adr/0021-environments-dev-test-on-aws-emulator-prod-on-aws.md),
[environments](../architecture/environments.md).

## 1. Thesis

Fundamentals of Data Engineering (Reis and Housley, ch. 4, p. 119) advises small teams to use managed and SaaS tools as far as
possible and spend limited bandwidth on problems that add business value. Kubernetes Up and Running (3rd ed., ch. 18, p. 235)
advises using cloud storage for replicated stateful data instead of running it yourself, until the scale justifies a team.

Claim to test: for a small team, running the same credit risk platform on managed AWS services (target B) costs less operational
effort at an acceptable price than running the open-source components on EKS (target A). Nothing in the posts assumes the answer.

Same system, two targets: target A `eks-oss` (PostgreSQL, Kafka, Redis and MinIO in cluster; KMS from AWS) and target B `aws-managed`
(RDS, MSK, ElastiCache, S3, Secrets Manager, KMS; ClickHouse, Keycloak, Triton on EKS).

## 2. Method

- **One codebase:** one trunk, two target folders, same images by digest (ADR-0020). Cited: DORA trunk-based development;
  Software Engineering at Google ch. 16 pp. 160-162; Wilson ch. 1 p. 14. Twelve-Factor III and X caveats.
- **Identical workload:** the same load generator and profile, from a client outside the VPC, same data and same application
  digests in both targets.
- **Metrics:**
  - end-to-end latency, application submitted to decision: p50, p95, p99
  - maximum stable rate (applications per second with no growing lag and no errors above the guard)
  - cost per 1,000 decisions: AWS bill for the run divided by decisions scored, times 1,000 (inference: unit economics applied to
    this system, after FDE ch. 3-4 on FinOps)
  - RTO and RPO under failure: kill a worker node in A; trigger Multi-AZ failover on RDS and MSK in B; measure time to recover
    and data lost
  - operational effort: lines of IaC and manifests to maintain, time for a version upgrade (PostgreSQL major, Kafka minor), alerts
    raised during the run
- **Well-Architected review:** six pillars (operational excellence, security, reliability, performance efficiency, cost
  optimization, sustainability; FDE ch. 3 p. 77) applied to both targets with the same questions. The official AWS framework text
  is not in the notebook; the pillars come from the book.

## 3. Differences to expect (to be checked, not assumed)

- Operations: A owns backups, failover and patching of PostgreSQL and Kafka; B delegates them.
- Reliability: in B, RDS, MSK and S3 sit outside the EKS failure domain; in A a cluster fault can take down data and compute
  together (inference).
- Cost: B's bill is higher per resource; A's cost is mostly people (FDE ch. 4 pp. 118-120, TCO and opportunity cost).
- Portability: A stays portable across clouds; B ties the system to AWS APIs (FSA ch. 4 p. 61).
- Integration risks in B: Debezium on RDS needs `rds.logical_replication` and the `rds_replication` role; MSK supports TLS,
  SASL/SCRAM and IAM, none required; cross-AZ traffic adds latency and transfer charges.

## 4. Threats to validity

- **Emulator fidelity:** the lab uses the AWS Emulator; no IAM or KMS policy enforcement, in-memory, MSK with 1 broker, RDS and
  ElastiCache control plane only. Only prod runs enter the comparison; lab runs only check that things work.
- **Single lab, single account, short sessions:** results are for one region, one instance type set, one weekday window. No
  claim beyond that.
- **Asymmetric optimization** (FDE ch. 4 pp. 148-149): tuning one target harder than the other would bias the result. Mitigation:
  same time box for tuning in each target, tuning actions logged, instance sizes chosen from one rule.
- **Author effort:** one person built both; effort numbers reflect that person's skill and prior time with Kubernetes.
- **Workload realism:** synthetic applications generated from the dataset.

## 5. Already measured

Load tests on the Minikube lab, before the AWS work. They show the system and the method, not AWS results:

- [2026-11-27 full flow baseline](../03-handoff/loadtest-2026-11-27-full-flow.md): stable at 50 applications/s.
- [2026-11-28 after the fixes](../03-handoff/loadtest-2026-11-28-after-fixes.md): stable at 100 applications/s, first decision
  p50/p95/max 3.17/3.86/4.85 s at that rate; the API tier saturates first at 150/s.
- [Emulator compatibility spike](../03-handoff/aws-emulator-compatibility.md): what runs on the emulator, and the gaps.

## 6. Pending

- Real AWS pre-prod run: IAM Access Analyzer `validate-policy` and allowed/denied calls per role.
- Prod session on target A, then on target B: the metrics in section 2, under the same profile.
- Failure injection (RTO and RPO) in each target.
- Cost per 1,000 decisions from the actual bills.
- Operational effort counts, including one upgrade in each target.
- Written results and a decision on the thesis, including cases where it does not hold.

## 7. Post structure

1. Why compare, and the claim. 2. The system and the two targets. 3. One trunk, not two branches. 4. The test environment and its
limits. 5. Method and metrics. 6. Results per pillar (when measured). 7. Threats to validity. 8. What I would do for a team of
other size.
