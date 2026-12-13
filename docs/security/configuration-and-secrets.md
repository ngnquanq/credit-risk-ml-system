# Configuration and secrets

Two kinds of settings, handled differently.

| | Config | Secret |
|---|---|---|
| What | Where services find each other, topic names, bucket names, replica counts | Passwords, keys, tokens, client secrets, encryption keys |
| Safe in git | Yes | Never |
| Lives in | `platform/config/endpoints/endpoints.env` (addresses), overlays in `platform/environments/` (per environment), each service's own ConfigMap (its own settings) | A Kubernetes Secret created outside git |
| Read by pods through | `envFrom` or `valueFrom.configMapKeyRef` on `shared-endpoints` | `secretKeyRef` or `secretRef` |

A hostname like `kafka-broker.data-services.svc.cluster.local` is config, not a secret (Twelve-Factor III counts it as a per-deploy value). `endpoints.env` is public by design, and a test fails if a key in it looks like a secret.

## Where addresses live

One definition per address in `platform/config/endpoints/endpoints.env`. `make k8s-shared-config` creates the `shared-endpoints` ConfigMap in every namespace that reads it, and every service that is applied with `kubectl apply -k` also includes it as a Kustomize component.

How each kind of consumer reads it:

| Consumer | How |
|---|---|
| A pod env var with the same name | `envFrom: shared-endpoints` |
| A pod that wants one key under its own name | `valueFrom.configMapKeyRef` |
| A Knative `KafkaSink`/`KafkaSource` (a spec field) | `replacements` in the service's `kustomization.yaml` |
| A shell script in a ConfigMap | the pod gets the variable and the script reads `$CLICKHOUSE_HOST` |
| Python rendered at runtime from a template (serving watcher, MLflow poller) | `${NAME}` in the template, filled from the watcher's own environment |
| A file rendered by `make` (pgbouncer, Knative serving config) | a `<set-via-NAME>` placeholder that the Make target fills from `endpoints.env` |

Still written out in full, with the reason, in `tests/unit/infra/test_endpoints_single_source.py`: the Feast `feature_store.yaml` used inside the scoring bundle, and the generated Kubeflow pipeline file.

## Public host names

The names users type (`auth.`, `apply.`, `staff.` plus the domain) are defined once in `platform/config/public-hosts/hosts.env`. They are per-environment: an overlay such as `platform/environments/uat` patches the `public-hosts` ConfigMap, and everything follows.

| Used by | How it reads them |
|---|---|
| Portals (`OIDC_ISSUER`, `PORTAL_BASE_URL`), Keycloak (`KC_HOSTNAME`), API (`APP_OIDC_ISSUERS`) | `configMapKeyRef` on `public-hosts`, then `https://$(AUTH_HOST)/...` in the next env entry |
| Keycloak realm files (redirect URIs) | `${APPLY_HOST}` and `${STAFF_HOST}`, which Keycloak fills from its environment the same way it already fills client secrets (the local generator overwrites these fields for localhost) |
| Ingress hosts (a field, not an env var) | `replacements` in the environment overlay. The base manifests keep the dev default, and a test checks it equals `hosts.env` |
| Portal `allowedOrigins` (`next.config.mjs`) | `PORTAL_BASE_URL` when it is set. Whether Next.js reads it at start-up or bakes it in at build time was not verified; behind ingress-nginx it may not be needed at all |

## Kafka topic names

Topic names are a contract between services, so they live in `contracts/topics/topics.env` (one `TOPIC_*` key per topic, with the producer and consumer in a comment). A Kustomize component turns it into the `shared-topics` ConfigMap, and:

- the topic-creation Job creates every topic in the list;
- Flink's and Feast's ConfigMaps, and the Knative sinks and source, are filled by `replacements` from it;
- the consumers read the one they need with `configMapKeyRef`;
- the load-test cleanup script looks its subset up by key.

Python code and the Flink Dockerfile keep a local default for each topic. A test checks that every topic name spelled anywhere in code, manifests or scripts is in the list (it caught a stale `hc.application_external`), and that no manifest or script writes a name out.

## Image tags

Manifests name our images without a tag (`image: flink-pyflink`). `platform/config/images` is a Kustomize component that sets every tag in one place: `dev` for the images the Makefile builds (`IMAGE_TAG`, same value, checked by a test) and a pinned version for third-party ones such as Kafka UI. A test fails if a manifest uses `:latest`. For a release, the environment overlay replaces the tag with a digest, which is what gate 1.5 of the release checklist asks for.

## Secrets today

The local lab uses `make` targets to create Secrets from environment variables in the local `.env` file. The table also lists Secrets supplied by External Secrets Operator.

| Secret | Namespace | Keys | Used by | Created by |
|---|---|---|---|---|
| `db-secrets` | data-services | `POSTGRES_PASSWORD` | operational database | `k8s-secrets` |
| `minio-root-credentials` | data-services | `MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD` | data MinIO | `k8s-secrets` |
| `api-secrets` | api-gateway | `OPS_DB_PASSWORD`, `MINIO_ACCESS_KEY`, `MINIO_SECRET_KEY` (env), `APP_PII_KEKS`, `APP_PII_HMAC_KEY` (read-only files) | Loan API, decision recorder | `k8s-secrets` |
| `audit-secrets` | api-gateway | `verifier-dsn` | audit verification job | not created by `make`; External Secrets only |
| `cdc-db-secrets` | data-services | `CDC_DB_PASSWORD` | Debezium | `k8s-cdc` |
| `model-serving-minio-credentials` | model-serving | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | serving MinIO root | `k8s-model-serving` |
| `feast-registry-reader` | kserve | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | scoring, read-only on `feast-registry` | `k8s-model-buckets` |
| `feast-registry-writer` | feature-registry | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Feast apply job and stream, read and write on `feast-registry` only | `k8s-model-buckets` |
| `triton-models-reader` | model-serving | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Triton, read-only on `triton-models` | `k8s-model-buckets` |
| `promoter-storage-writer` | model-serving | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | promoter, read and write on `triton-models` and `model-bundles` only | `k8s-model-buckets` |
| `model-bundles-reader` | kserve | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | scoring and the monitoring job, read-only on `model-bundles` | `k8s-model-buckets` |
| `monitoring-clickhouse-reader` | kserve | `CLICKHOUSE_USER`, `CLICKHOUSE_PASSWORD` | monitoring job, read-only on `application_mart` | `k8s-monitoring-clickhouse-user` |
| `drift-discord` | monitoring | `url`, optional `mention` | drift alert receiver | External Secrets on `eks-oss` and `aws-managed`, `k8s-discord-webhook` in the local lab |
| `ops-db-credentials` | data-services | `username`, `password` (basic-auth) | CloudNativePG bootstrap of the operational database | not created by `make`; External Secrets only |
| `keycloak-admin`, `keycloak-db-credentials`, `keycloak-clients` | identity | admin password, DB password, client secrets | Keycloak | `k8s-identity-secrets` |
| `portal-secrets` | portals | `staff-portal`, `applicant-portal` | the two portals | `k8s-portals` |

### Secrets as files, and encrypted in etcd

Key material that can end a company (the PII KEKs and the HMAC key) is read from files, not the environment: the API mounts them at
`/var/run/crs-keys` (Secret volume, mode 0400, read-only) and the settings read `APP_PII_KEKS_FILE` and `APP_PII_HMAC_KEY_FILE`.
The plain `APP_PII_*` variables still work for `.env` and the local stack and log a warning. Why: an environment variable shows in
`kubectl describe pod`, `/proc/<pid>/environ`, child processes and crash reports; a 0400 file does not. Passwords and client
secrets (`OPS_DB_PASSWORD`, `MINIO_*`, the portals' OIDC client secrets) are still `secretKeyRef` environment variables.
Stored Secrets are encrypted in etcd on the lab (`make k8s-etcd-encryption`, details in
[key management](key-management.md#etcd-encryption-at-rest-o7)); a test (`tests/unit/ops/test_secrets_at_rest.py`) fails if a manifest
delivers the key entries as environment variables.

## Places where a secret passes through something that is not a Secret

These work, but a secret ends up in a ConfigMap or a rendered file. They are the first things to fix when a real secret manager arrives.

1. **Feast has its own registry users** (`feast-registry-reader`, `feast-registry-writer`), limited to the `feast-registry` bucket, so no workload outside `model-serving` holds the serving MinIO root credentials. The old bento builder ConfigMap and the `dockerhub-creds` Secret are gone with the Docker-based serving flow.
2. **`platform/storage/operational-db/05-pgbouncer-config.yaml.template`** is rendered with the database password and its md5 hash. It is now a Secret (`pgbouncer-config`, mounted with mode 0440 and `fsGroup` 70), still rendered by `make k8s-pgbouncer` and piped to `kubectl`. On a cluster that ran the old target, delete the old ConfigMap of the same name.
3. **MinIO and MLflow `values.internal.yaml`** carry `<set-via-MINIO_*>` for Helm. Helm stores release values in a Secret, which is acceptable, but the keys should come from an existing Secret (`auth.existingSecret`).

## Using a real secret manager

Kubernetes documents two ways to keep secrets outside the cluster's own store: a Secrets Store CSI Driver that mounts them from an external store, or syncing them into ordinary Secrets from one. Both leave the pod manifests unchanged, because pods already read named Secrets.

For this repository the smallest change is an operator that creates the Secrets above from the cloud provider's secret manager (External Secrets Operator is the common choice; the sources in the project notebook name it and the CSI driver, but do not compare them). Then:

- `make k8s-secrets` and the other `kubectl create secret` lines go away for that environment.
- Each environment overlay in `platform/environments/` declares which external entries feed which Secret. The Secret names and keys in the table above stay the same.
- Items 1 and 2 above are fixed first, because they currently bypass Secrets entirely.
- Rotation then becomes a change in the secret manager. A pod only sees a new value after it restarts, unless the secret is mounted as a file.

### External Secrets Operator

`platform/foundation/external-secrets/` holds the operator and the declarations. Nothing applies it except `make k8s-external-secrets`; it has not been run against a cluster yet.

| Part | What it is |
|---|---|
| `vendor/v2.15.0-external-secrets.yaml` | The release manifest of External Secrets Operator v2.15.0, unchanged, version in the file name. The root `kustomization.yaml` moves it from the `default` namespace into `external-secrets` and patches the certificate controller's namespace arguments. |
| `stores/cluster-secret-store.yaml` | `ClusterSecretStore` `aws-secretsmanager`, region `us-east-1`, auth by static keys from Secret `external-secrets/aws-credentials` (keys `access-key-id`, `secret-access-key`; created outside git). Web identity needs an OIDC issuer the emulator can reach. On real AWS the target overlay swaps the auth block for the controller's role (IRSA). |
| `secret-mappings/external-secrets.yaml` | One `ExternalSecret` per Secret in the table above that always exists. The optional ones (`kafka-client-credentials` per namespace, `knative-kafka-auth`, `feast-redis-auth`, `feast-redis-server-auth`, `audit-secrets`) live in `components/` and come in only with the component that turns that feature on (Kafka SASL, Redis AUTH, audit verifier). Each reads the Secrets Manager secret `crs/<namespace>/<secret name>`, a JSON object whose properties are exactly the keys of the Kubernetes Secret, so names and keys do not change. |
| `components/emulator-endpoint/` | Optional, test only. Sets `AWS_SECRETSMANAGER_ENDPOINT`, `AWS_STS_ENDPOINT` and `AWS_CA_BUNDLE` on the controller from ConfigMaps `eso-aws-endpoints` and `emulator-ca`. The store has no field for an endpoint or CA; the CA part is inferred from the SDK, not run. |

The `make` targets that create Secrets stay for the local lab. In an environment that uses the operator, do not run them: both would own the same Secret. Secrets Manager entries are created outside the operator (Terraform, or the test loader). Items 1 and 2 above are done.

On `eks-oss` and `aws-managed`, provision `crs/monitoring/drift-discord` separately in AWS Secrets Manager as a JSON object with `url` and an optional `mention`. On rotation, update that entry, confirm External Secrets Operator (ESO) has synced it, and restart `drift-receiver` so it reads the updated environment variables. Verify delivery with `AlertPathHeartbeat` and `drift_receiver_discord_deliveries_total{status="204"}`. [Alert delivery runbook](../runbooks/alert-delivery.md#rotate-the-discord-webhook)

## Transport security (Kafka, Redis, PostgreSQL)

Everything defaults to what the lab runs today: plaintext, no AUTH. A target switches it on with configuration, and the running stack does not change until then.

### Kafka

One set of variables for every client, read by `libs/transport_security/kafka_security.py`:

| Variable | Meaning | Default |
|---|---|---|
| `KAFKA_SECURITY_PROTOCOL` | `PLAINTEXT`, `SSL`, `SASL_PLAINTEXT` or `SASL_SSL` | `PLAINTEXT` |
| `KAFKA_SASL_MECHANISM` | `SCRAM-SHA-512` or `SCRAM-SHA-256` | `SCRAM-SHA-512` |
| `KAFKA_SASL_USERNAME`, `KAFKA_SASL_PASSWORD` | SCRAM credentials, from a Secret | unset |
| `KAFKA_SSL_CA_LOCATION` | PEM CA file for the brokers; unset uses the system store (enough for MSK) | unset |

A wrong value or SASL without credentials stops the client at start-up. Each client renders the same settings in its own dialect: `confluent_kafka` keys (bureau and feature consumers, decision recorder, topic Job, `create_topics.py`), `kafka-python` arguments (Feast stream processor, schema sampler) and Flink SQL `properties.*` lines (both Flink jobs, with the CA as a PEM truststore). Because the Feast and Flink images are built from their own folders, each carries a copy of the helper; a test fails if a copy differs.

Pods get the values from two optional sources, so nothing changes while they are absent:

| Source | Namespace | Keys |
|---|---|---|
| ConfigMap `kafka-client-security` | data-services, api-gateway, feature-registry | `KAFKA_SECURITY_PROTOCOL`, `KAFKA_SASL_MECHANISM`, `KAFKA_SSL_CA_LOCATION` (`/etc/kafka-ca/ca.crt`) |
| Secret `kafka-client-credentials` | same | `KAFKA_SASL_USERNAME`, `KAFKA_SASL_PASSWORD` (External Secrets) |
| ConfigMap `kafka-ca` | same | `ca.crt`, from `make k8s-transport-ca` (internal CA) or the cloud CA |

The Flink job manager and task managers also mount `kafka-ca`: the truststore path in the SQL is read on them. The credentials are part of the job graph Flink keeps, which is a limit of passing them in SQL.

Knative and Debezium have no client code of ours, so they are optional kustomize components, not enabled by default:

- `platform/ml/knative/components/kafka-auth`: sets `net.sasl` and `net.tls` on the `KafkaSource` and `auth.secret.ref` on both `KafkaSink`s. All of it reads one Secret, `kserve/knative-kafka-auth`, with keys `protocol`, `sasl.mechanism`, `user`, `password`, `ca.crt`. `kafka-source-role` now allows `get` on that Secret name only (it used to allow `get, list` on every Secret in `kserve`; no pod used the ServiceAccount).
- `platform/foundation/integration/cdc/components/kafka-auth`: `CONNECT_SECURITY_PROTOCOL`, `CONNECT_SASL_*` and `CONNECT_SSL_TRUSTSTORE_*`, repeated for the `PRODUCER_`, `CONSUMER_` and `ADMIN_` prefixes, from `kafka-client-credentials`. Not run: the prefix handling of the Debezium image is from its documentation.

The emulator's MSK works with SASL/SCRAM over TLS and one broker (P0), so the test target can switch this on end to end.

### Redis

The Feast online store connection string and the coordination client (database 1) read three variables, always defined in `feast-config`: `FEAST_REDIS_SSL` (`false`), `FEAST_REDIS_CA_CERTS` (empty) and `FEAST_REDIS_PASSWORD` (empty). The password comes from the optional Secret `feast-redis-auth` (key `FEAST_REDIS_PASSWORD`), listed after the ConfigMap so it wins. Feast expands `${VAR}` in `feature_store.yaml` and leaves an unset one as text, which is why the off values are explicit. Use a password without commas that is not all digits (Feast splits the string on commas and decodes values as JSON). `services/feature-store/deploy/components/redis-secure` turns the server side on (TLS port only, `--requirepass`, a cert-manager certificate from `crs-internal-ca`); it needs Secret `feast-redis-server-auth` with the same password. Scoring reads the same Redis and needs the same three variables in its own `feature_store.yaml` (scoring is another folder).

### PostgreSQL

The Debezium role is made by `cdc-role-job.yaml`. `CDC_REPLICATION_MODE` in `cdc-config` is `alter-role` (default: `ALTER ROLE ... REPLICATION`, in-cluster PostgreSQL) or `rds` (`GRANT rds_replication`, because RDS refuses the attribute). The `rds` branch has not run against RDS: the emulator accepts the statement without effect. Client `sslmode` for the API is a separate setting (`APP_OPS_DB_SSLMODE`).

## ServiceAccounts

Every workload that talks to Kafka or AWS has its own ServiceAccount with `automountServiceAccountToken: false` and no annotations, so a cloud overlay attaches a role with one annotation (IRSA) and nothing else changes. Done for the bureau and feature consumers, decision recorder, audit verification, Feast stream and apply, Flink (job and task managers share `flink`, submit jobs share `flink-submit`), Debezium and the topic Job. A pod that already runs needs a re-apply to pick up its ServiceAccount.

This part is a design for the secret manager and for Kafka and Redis security: it has been rendered with `kubectl kustomize` and unit-tested, not applied to a cluster.

Keys, certificates and compromise recovery: [key management](key-management.md), [runbook](key-compromise-runbook.md), [NIST mapping](nist-control-mapping.md).
