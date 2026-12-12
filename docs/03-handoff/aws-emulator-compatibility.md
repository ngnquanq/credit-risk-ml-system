# AWS Emulator compatibility (phase P0 spike)

Date: 2026-11-28. Purpose: decide which AWS services the platform can use on the local AWS Emulator in the test
environment, before the Terraform modules and adapters (P1 to P4) are written. Target A is `eks-oss` (EKS plus
open-source components, S3 in place of MinIO). Target B is `aws-managed` (RDS, MSK, ElastiCache, S3, Secrets Manager,
KMS; ClickHouse, Keycloak and Triton stay on EKS).

## 1. What was tested and how

| Item | Value |
|---|---|
| Emulator | AWS Emulator v1.0.757 (LTS stream), package `aws-emulator-1.0.757-1-x86_64.rpm` |
| Image | `crs/aws-emulator:1.0.757`, id `sha256:070f2344d27e...`, 1.6 GB, built on the lab host Docker from `infra/emulator/Dockerfile`; never pushed |
| Package check | Build verifies the detached `.sig` against the AWS publishing key; fingerprint must be `98BC F336 A3BE 53B7 34E9 67C5 2E5B F49B D940 F624`. Output: `Good signature from "SSM Publishing"`. |
| Run | Container on docker network `mlops` (the Minikube network) at fixed IP 192.168.49.50, bound to that address only, no published host ports, memory limit 3g, non-root (uid 1000), telemetry off, ports 9297 (API) and 9298 to 9330 (resource endpoints). `infra/emulator/run.sh` |
| Auth | The emulator checks request signatures (SigV4) with its own keys, written to `emulator_credentials`; clients read that file through `AWS_SHARED_CREDENTIALS_FILE`. No secret was printed or committed. |
| TLS | Own CA (`ca.pem`). Clients use `AWS_CA_BUNDLE`; pods get the CA from a ConfigMap and credentials from a Secret in a throwaway namespace `aws-probe` (deleted). |
| State | In memory only. A restart loses every resource (section 4). |
| Reachability | Host: yes. Pod in `aws-probe`: yes (`sts get-caller-identity`, S3 put/get, full core probe repeated in the pod: same 17 pass and 2 expected fails). |
| Lab | Host Python 3.12 venv with pinned boto3 1.35.99, minio 7.2.0, confluent-kafka 2.5.3, redis 5.2.1, psycopg2 2.9.10; kafka-python 2.0.2 in `python:3.11.11-slim` (it does not import on Python 3.12, unrelated to the emulator); Terraform 1.12.1 with AWS provider 5.100.0. |

Evidence logs are on the lab under `~/crs-logs/p0/` (mode 600). Probe scripts: `infra/emulator/probes/`; Terraform:
`infra/terraform/probe/`.

## 2. Compatibility matrix

Result values: works, partial, fails, not tested. "A" is target eks-oss, "B" is target aws-managed, both in the test
environment (Minikube plus emulator).

| Service | Operation or data plane | Result | Evidence | Consequence for A | Consequence for B |
|---|---|---|---|---|---|
| S3 | Create bucket, put, get, list, head, delete, multipart (2 x 5 MiB), versioning, default encryption config (boto3, path style, `s3v4`) | works | `core.log`: all PASS | Use S3 in test for the four MinIO buckets and `pg-backups` | Same |
| S3 | Presigned GET and PUT | works with `signature_version=s3v4` only | With default boto3 signing the URL returned 403; after pinning `s3v4`: GET 200, PUT 200 | Every client that presigns must pin `s3v4` (P1 item "gather S3 config") | Same |
| S3 | Presigned POST with `content-length-range` and `Content-Type` conditions | works, size condition enforced | POST 204, stored length 100; oversize POST returned 400 | Document upload can move from minio-py to boto3 presigned POST and be tested | Same |
| S3 | minio-py 7.2.0 (put, get, presigned PUT, bucket_exists) against the emulator with the CA | works | `minio-py ... PASS get=b'abc' presigned_put=200` | The API document client can stay on minio-py if wanted | Same |
| S3 | Triton CPU, `--model-repository=s3://https://192.168.49.50:9297/triton-models`, explicit load of a FIL model | works with one workaround | Pod log `successfully loaded 'credit_risk'`, `READY`; infer returned a 2x2 probability tensor; repository index, unload and load all 200. Without the workaround: `curlCode: 60, SSL peer certificate ... was not OK` | Triton reads the model repository from emulator S3. aws-sdk-cpp in Triton ignores `AWS_CA_BUNDLE`, `SSL_CERT_FILE` and `CURL_CA_BUNDLE`; the emulator CA must be appended to `/etc/ssl/certs/ca-certificates.crt` (an init container does it, see `probes/pod-triton.yaml`). Real AWS needs no workaround. | Same |
| KMS | CreateKey, alias, GenerateDataKey, Encrypt, Decrypt with EncryptionContext (wrong context rejected) | works | `roundtrip=b'pii' context enforced` | `KmsKeyWrapper` can be contract-tested | Same |
| KMS | EnableKeyRotation, RotateKeyOnDemand | works | Ciphertext made before rotation still decrypts after it | Rotation path testable | Same |
| KMS | GetParametersForImport and ImportKeyMaterial (Origin EXTERNAL) | works | Key `Enabled`, encrypt/decrypt round trip | Works, but does not give stable keys across restarts (section 3) | Same |
| KMS | Key policy and IAM enforcement | not tested | The emulator documents that it does not execute key policies; only a missing key was seen, surfacing as `AccessDeniedException` | Test cannot prove least privilege | Same |
| Secrets Manager | CreateSecret, GetSecretValue, PutSecretValue, AWSCURRENT and AWSPREVIOUS, tags, list, delete (force) | works | `current=v2 previous=v1` | Secrets from Terraform and ESO-style reads testable | Same |
| Secrets Manager | RotateSecret | partial | `AccessDeniedException: Secrets Manager cannot invoke the specified Lambda function` (no Lambda in this emulator setup) | Do not rely on automatic rotation in test; rotate by `PutSecretValue` | Same; MSK SCRAM secret rotation is manual in test |
| STS | GetCallerIdentity | works | `arn:aws:iam::000000000000:user/emulator` | | |
| STS | AssumeRole | partial | Denied for the default user because the role trust policy does not name it, so trust policies are evaluated | Test roles need a trust policy that names the caller | Same |
| STS | AssumeRoleWithWebIdentity | partial | Dummy string: `not a valid JWT`. Shape-valid unsigned JWT with no OIDC provider: `No OpenIDConnect provider found`. With `create_open_id_connect_provider`: `Couldn't retrieve verification key from your identity provider`. The emulator does fetch the issuer's discovery document and JWKS. | IRSA flow needs a reachable issuer with TLS the emulator trusts (for example Keycloak or a small JWKS server). Not built in this spike. Until then pods use the emulator's static credentials. | Same |
| IAM | Role, policy, attachment, OIDC provider create | works | Terraform `aws_iam_role`, `aws_iam_policy`, attachment applied | IAM policy documents from `provision-buckets.sh` can be applied but are not enforced as allow/deny on S3 or KMS | Same |
| EC2 (network) | VPC, two subnets, security group, ingress rule | works | Terraform applied | The security group matters: ElastiCache data-plane connections are dropped unless an inbound rule admits them | Same |
| EKS | CreateCluster (control plane object) | works | `aws_eks_cluster` applied in 1 s; no pods run (stated by the emulator) | Terraform for EKS validates; Minikube stays the "EKS" for workloads | Same |
| ECR | Create repository (immutable tags, scan on push), GetAuthorizationToken | works | Terraform applied; token issued, repository URI `192.168.49.50:9297/p0/probe` | | |
| ECR | Push and pull an image (skopeo v1.16.1 in a container, CA mounted) | fails | `initiating layer upload to /v2/p0/probe/blobs/uploads/ ... unsupported: the operation is unsupported`; list-tags also `unsupported` | Images cannot go through the emulator registry. Test builds keep loading images into the Minikube daemon; the ECR module is validated with Terraform only | Same |
| RDS | CreateDBInstance postgres 15 with parameter group `rds.logical_replication=1`, subnet group | works (control plane) | Terraform applied in 1m20s; endpoint 192.168.49.50:9299, status `available`, engine 15.17 | | Control plane testable |
| RDS | psql connection | partial | Requires TLS (`sslmode=require`; `disable` gives `no pg_hba.conf entry ... no encryption`). `SELECT version()` returns `PostgreSQL 15.17`, but the server is the emulator's own SQL engine: `show wal_level` is `unrecognized configuration parameter` | Not used in A (A keeps in-cluster PostgreSQL) | Clients must use `sslmode=require` |
| RDS | Run `services/loan-api/schema/001..007.sql` | fails | 001 and 002: `syntax error at or near "("` (from `DEFAULT NOW()`). With `NOW()` rewritten to `CURRENT_TIMESTAMP`: `CREATE OR REPLACE FUNCTION/TRIGGER` fails, `COMMENT ON` fails, `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` fails (003, 004, 006, 007), only 005 passes. `GENERATED ... AS IDENTITY` also fails. | | The real schema cannot be loaded. In test, B uses the in-cluster PostgreSQL (CloudNativePG) and keeps RDS for the Terraform control plane only |
| RDS | `CREATE PUBLICATION`, `pg_create_logical_replication_slot`, `pg_logical_slot_peek_binary_changes`, `pg_replication_slots` | fails | `syntax error at or near "publication"`, `no such function: pg_create_logical_replication_slot`, `relation "pg_replication_slots" does not exist`. `GRANT rds_replication` and `ALTER ROLE ... REPLICATION` are accepted (no effect). | | Debezium cannot be tested against emulator RDS; the Debezium connector snapshot test was skipped for this reason |
| MSK | CreateCluster (2 brokers via Terraform; 1 broker via API), GetBootstrapBrokers | works | Terraform applied in 1 s; `ACTIVE`; plaintext, TLS and SASL/SCRAM listeners are opened on ports from the 9298 to 9330 range | | |
| MSK | Data plane with 2 brokers | fails | Both brokers advertise the same `host:port` with node ids 1 and 2; librdkafka flips the broker name, `create_topics` times out, produce delivers 0/30, commit fails `_NO_OFFSET`, transactions time out | | Test tfvars must use 1 broker. Prod uses 2 or 3 (real MSK). A difference to record in the blog. |
| MSK | Data plane with 1 broker, confluent-kafka 2.5.3: AdminClient create topic (3 partitions), produce `acks=all` idempotent, consumer group with manual synchronous commit, committed offsets, lag, resume after commit, list groups, transactional produce | works | `delivered=30/30`, `consumed=30 committed_sum=30 end_sum=30 lag=0`, `no redelivery after commit`, transaction `ok` | | The recorder and consumers run unchanged |
| MSK | kafka-python 2.0.2 (Feast): admin create, produce acks=all, consume, commit | works | `produced=5 consumed=5 committed=5` | | Feast stream processor runs unchanged |
| MSK | Topic auto-create on produce | fails (disabled) | Produce to a missing topic times out | | Matches the plan: topics created by AdminClient |
| MSK | SASL/SCRAM-SHA-512 over TLS (secret `AmazonMSK_*` with CMK, BatchAssociateScramSecret) | works, auth enforced | Create topic, produce, consume pass; wrong password rejected (`Broker transport failure`) | | The `security.protocol` and SCRAM settings from P1 item 4 can be tested end to end |
| Flink | PyFlink 1.17 mini-cluster in a pod with `flink-pyflink:dev`: Kafka source (earliest to latest offset, bounded) then Kafka sink | works (batch) | `flink source count: [20]`, sink read back 20 rows `{"id":19,"v":"ROW19"}`. Streaming checkpoints and exactly-once sink were not run; transactional produce works (above). | | |
| Knative KafkaSource | | not tested | Needs a cluster-wide Knative Kafka config change; out of the rules | | |
| ElastiCache | CreateReplicationGroup redis 7.1, non-cluster, 1 node (Terraform) | works (control plane) | Applied in 30 s; primary endpoint 192.168.49.50:9300; `cluster_enabled=0`. A second `plan` wants to replace it because the emulator picks the port and the provider reads `port` back as drift; fixed with `lifecycle { ignore_changes = [port] }`, then `No changes` | | Terraform module needs `ignore_changes = [port]` in test |
| ElastiCache | Data plane access | partial | Connections are dropped until the security group has an inbound rule (`aws_vpc_security_group_ingress_rule`); then PING works | | |
| ElastiCache | `SELECT 1` (DB 1) | fails | `DB index is out of range`; only DB 0 is accepted although `CONFIG GET databases` says 16 | | The coordination DB (`FEAST_COORDINATION_DB=1`) cannot be used on the emulator |
| ElastiCache | EVALSHA, SCRIPT LOAD, EVAL, `readiness_*.lua` | fails | `unknown command 'SCRIPT'`, `unknown command 'EVALSHA'`; `ReadinessCoordinator` cannot run | | Readiness cannot be tested on emulator Redis |
| ElastiCache | HSET, HGETALL, SADD, ZADD, MULTI, XADD and others | fails | Only string commands work: SET, GET, MSET, MGET, INCR, EXPIRE, TTL, DEL, EXISTS, SCAN, KEYS, DBSIZE, FLUSHDB; the Feast Redis layout (hashes) fails | | In test, B uses in-cluster Redis (the same one A uses) |
| ElastiCache | AUTH and TLS | not tested | The data plane has no hash or script support, so a TLS and AUTH check would not change the decision | | Test AUTH and TLS against in-cluster Redis |
| Debezium Connect 2.7.3 | Connector against emulator RDS | not tested | Blocked by RDS (no publication, no slot, schema fails) | | Keep Debezium on the in-cluster PostgreSQL |
| External Secrets Operator | Custom endpoint and CA | not installed; source read | Section 6 | | |

## 3. KMS restart finding

Question: after the emulator restarts, can ciphertext produced before the restart be decrypted if the same key
material is imported into a new key?

Answer: no.

Steps (`probes/probe_kms_restart.py`, log `kms-restart.log`):

1. Create key K1 with `Origin=EXTERNAL`, import a fixed 32-byte material, alias `alias/kek`, encrypt `pii-before-restart`
   (ciphertext 84 bytes, decrypts fine).
2. Stop and start the emulator container.
3. Result after the restart: `describe_key(K1)` is `NotFoundException`; creating a new external key and importing the same
   material gives a different id (`118639eb-...` against `6199e288-...`); the alias can be recreated for the new key.
4. Decrypt of the old ciphertext fails in all three forms (no `KeyId`, `KeyId` of the new key, `KeyId=alias/kek`) with
   `AccessDeniedException ... not authorized to perform kms:Decrypt`. A ciphertext made after the restart decrypts.

Cause: the ciphertext blob names the key id (the key id string appears inside the blob), and the emulator does not
persist keys. Importing the same material does not restore the old key id, so the blob cannot be resolved. The error
text is misleading (it says access denied, not key not found).

Consequences and recommendation for PII data in the test environment:

- The P4 idea "fixed import key material keeps the KEK across restarts" does not work. Remove it from the plan.
- Treat the emulator KMS as ephemeral. Any `PiiCipher` data written under an emulator KMS key is lost for decryption
  on the next emulator restart.
- Test-env policy: PII rows written while the emulator KMS is the key wrapper are disposable. `make test-env-up` must
  either wipe the PII tables (and the test applicants) when it detects a fresh emulator, or run the PII path with
  `LocalKeyring` and use `KmsKeyWrapper` only in the contract tests and in the e2e run that creates and reads its own
  data within one emulator lifetime.
- Never copy production-like or real personal data into a test environment backed by the emulator KMS.
- The `key_id` stored per row must stay a short alias (`kms1`) as planned, not the KMS key id, so a rebuilt key under
  the same alias needs only re-encryption of new data, not a schema change.

## 4. Restart and Terraform

After an emulator restart, `terraform plan` against the old state refreshes, finds every resource missing, and plans to
create them; `terraform apply` then recreates them (tested with a bucket and a key; ids change, for example the key id).
`make test-env-up` can therefore run `terraform apply` again after a restart without clearing state, but anything that
stores generated ids (the endpoints ConfigMap, secrets in the cluster) must be regenerated from the new outputs.

## 5. Terraform per-resource results

Provider `hashicorp/aws` 5.100.0, Terraform 1.12.1, endpoints for s3, kms, secretsmanager, iam, sts, ec2, eks, ecr, rds,
kafka and elasticache all pointing to the emulator, `s3_use_path_style = true`, `custom_ca_bundle` set,
`skip_credentials_validation`, `skip_metadata_api_check`, `skip_requesting_account_id`. Credentials from the
emulator's file only. Files: `infra/terraform/probe/*.tf`.

All 23 resources applied on the first run (after fixing two input mistakes: `password` conflicts with
`manage_master_user_password`, and the CA file permissions). Destroy removed all 23.

| Resource | Apply | Time |
|---|---|---|
| `aws_s3_bucket`, `aws_s3_bucket_versioning`, `aws_s3_bucket_server_side_encryption_configuration` | ok | 0 to 1 s |
| `aws_kms_key` (rotation enabled), `aws_kms_alias` | ok | 4 s, 0 s |
| `aws_secretsmanager_secret`, `aws_secretsmanager_secret_version` | ok | 0 s |
| `aws_iam_role`, `aws_iam_policy`, `aws_iam_role_policy_attachment` | ok | 0 s |
| `aws_vpc`, 2 x `aws_subnet`, `aws_security_group` | ok | 10 s (VPC) |
| `aws_vpc_security_group_ingress_rule` | ok | needed for ElastiCache data plane |
| `aws_eks_cluster` | ok | 1 s (destroy 1m12s) |
| `aws_ecr_repository` | ok | 0 s |
| `aws_db_subnet_group`, `aws_db_parameter_group` (postgres15, `rds.logical_replication`), `aws_db_instance` (postgres 15, db.t3.micro) | ok | 1m20s (destroy 1m0s) |
| `aws_msk_cluster` (2 brokers, TLS_PLAINTEXT) | ok (control plane); data plane needs 1 broker | 1 s |
| `aws_elasticache_subnet_group`, `aws_elasticache_replication_group` (redis 7.1, non-cluster, 1 node) | ok, then drift on `port` until `ignore_changes = [port]` | 30 s |

Not tested with Terraform: `aws_eks_node_group`, the EKS OIDC provider for IRSA, `aws_msk_scram_secret_association`
(done through the API instead), MSK configuration resources, S3 bucket policy and lifecycle resources, KMS key policies.
Second plan after the `ignore_changes` fix: no changes.

## 6. External Secrets Operator and a custom endpoint

Read with `gh api` from `external-secrets/external-secrets` (chart tag `helm-chart-2.15.0`), `providers/v1/aws`:

- The `SecretStore` AWS provider has no field for an endpoint or CA in its CRD (`secretstore_aws_types.go` has `auth`
  with `secretRef` or `jwt`, region, role, service, session tags, prefix).
- The endpoint is an environment variable on the controller process:
  - `AWS_SECRETSMANAGER_ENDPOINT` for Secrets Manager (`secretsmanager/resolver.go`, custom EndpointResolverV2).
  - `AWS_STS_ENDPOINT` for STS (`auth/resolver.go`).
  - The Parameter Store and Certificate Manager providers have their own resolvers; only Secrets Manager matters here.
- The CA is not an ESO setting. The controller builds its clients with `config.LoadDefaultConfig` (aws-sdk-go-v2), which
  reads `AWS_CA_BUNDLE`. Set `AWS_CA_BUNDLE` on the controller Deployment and mount the emulator CA from a ConfigMap.
  This part is inferred from the SDK behaviour and the source, not run: ESO was not installed.
- Auth in test: `secretRef` with the emulator's static key pair held in a Secret. The `jwt` (service account token)
  path calls `AssumeRoleWithWebIdentity` and needs the issuer problem from section 2 solved.
- The test target needs an overlay that patches the ESO controller env (`AWS_SECRETSMANAGER_ENDPOINT`,
  `AWS_STS_ENDPOINT`, `AWS_CA_BUNDLE`) and a `SecretStore` with `secretRef`. Prod omits all three env vars.

## 7. Memory and stability

- Emulator container: 200 MiB right after start, 214 to 255 MiB while holding RDS, MSK (3 clusters), ElastiCache, EKS,
  keys and objects; cgroup peak 256 MiB over the whole spike (limit 3g). CPU idle 0%.
- The emulator hosts the RDS, MSK and ElastiCache endpoints inside the same process, so no extra containers.
- Probe pods: Triton CPU (limit 2 GiB) and PyFlink mini-cluster (limit 2 GiB) ran one at a time and were deleted.
  Lab host available memory stayed between 7.9 and 9.1 GB; the dev stack was not disturbed.
- Stable through about 40 minutes of probing, 4 container restarts, repeated Terraform apply and destroy. No crashes.
- Limits seen: no state across restarts; each of RDS, MSK and ElastiCache needs its own port from the range (3 ports
  used by 3 resources plus extra MSK listeners per access method); the emulator is not for load tests.

## 8. Consequences for the targets

Target A `eks-oss` in test: use emulator S3, KMS and Secrets Manager; keep in-cluster PostgreSQL, Kafka, Redis,
ClickHouse, Keycloak and Triton; images stay in the Minikube daemon (ECR push fails); Triton needs the CA init
container; all presigning clients pin `s3v4` and path style; IRSA is simulated by static credentials until an OIDC
issuer is provided.

Target B `aws-managed` in test: S3, KMS, Secrets Manager and MSK (one broker, SASL/SCRAM supported) can run on the
emulator data plane. RDS and ElastiCache are control plane only: Terraform applies them, workloads use the in-cluster
PostgreSQL (CloudNativePG) and Redis, and the differences are recorded: `rds_replication` grant path, Redis DB 1,
Lua scripts and Feast hash layout, TLS and AUTH on Redis, `sslmode=require` on Postgres. These are exactly the points
the real AWS session (P5) must prove, because the emulator cannot.

What the emulator cannot prove (also for the ADR): IAM and KMS key policy enforcement, bucket policies, MSK multi-broker
behaviour, RDS logical replication and Debezium snapshot, ElastiCache Lua and hash commands, performance.

## 9. Issues worth reporting upstream

- RDS SQL engine: `DEFAULT NOW()` and other function-call defaults, `GENERATED AS IDENTITY`, `CREATE OR REPLACE
  FUNCTION`/`TRIGGER`, `COMMENT ON`, `ADD COLUMN IF NOT EXISTS`, logical replication (publication, slots) unsupported.
- ElastiCache: DB index above 0 rejected although `CONFIG GET databases` returns 16; no hash, set, sorted set, list,
  stream, pub/sub, MULTI, EVAL or SCRIPT commands; `COMMAND COUNT` errors.
- MSK: two brokers advertise the same host and port, which breaks standard Kafka clients.
- ECR: blob upload (`/v2/<repo>/blobs/uploads/`) and tag listing return `unsupported`.
- KMS: unknown key id reports `AccessDeniedException` instead of `NotFoundException` or `InvalidCiphertext`.
- S3: presigned URLs signed with SigV2 return 403 (works with `s3v4`).
- STS web identity needs a discoverable issuer; there is no switch to accept unsigned tokens for tests.
- Terraform: ElastiCache `port` read back as drift because the endpoint port is chosen by the emulator.

## 10. Edge, operations and analytics services (probe of 2026-12-11)

Run on the lab with `infra/emulator/probes/probe_edge.py` and `probe_ops.py`, emulator 1.0.757. A row passes only when the
behaviour was observed, not when the API call succeeded. Probe resources were removed afterwards.

| Service | Behaviour | Result | Detail |
|---|---|---|---|
| WAFv2 | A byte-match rule on an ALB and on a REST stage | works | Matching request 403, clean request 200 |
| ALB | Listener rules with fixed responses | works | Default 200, path rule 404 |
| ALB | Forward to an IP target outside the emulator | fails | Target stays unhealthy (`Target.Timeout`), request 502; the emulator container itself reaches the backend |
| API Gateway REST | Deployed stage with a MOCK integration; stage throttling | works | 200 through the `execute-api` host name; 429 on 14 of 15 at 1 request/s |
| API Gateway REST | `HTTP_PROXY` to a backend outside the emulator | fails | "the integration's uri names an endpoint nothing in this emulator serves" |
| SNS and SQS | Publish reaches a subscribed queue | works | |
| CloudWatch | Log filter and Logs Insights query | works | |
| CloudWatch | A breached metric raises the alarm and notifies SNS | works | |
| CloudTrail | `CreateKey` appears in the event history | works | |
| S3 Object Lock | A locked version cannot be deleted until retention ends | works | Set it with `PutObjectLockConfiguration`; `CreateBucket(ObjectLockEnabledForBucket=True)` is rejected ("invalid bool `True`") |
| Athena | `CREATE EXTERNAL TABLE` over a CSV in S3 and a grouped query | works | Correct counts |
| SageMaker | Training job | simulated | A job naming an image that does not exist ends `Completed` and writes a 343-byte `model.tar.gz` |

Consequence: the load balancer and the API gateway can be tested for their rules, not as the path to the workloads on
Minikube. Training on SageMaker cannot be proved here.
