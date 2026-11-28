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

All are created by `make` targets from environment variables (`.env`, not committed). Nothing secret is in a committed manifest.

| Secret | Namespace | Keys | Used by | Created by |
|---|---|---|---|---|
| `db-secrets` | data-services | `POSTGRES_PASSWORD` | operational database | `k8s-secrets` |
| `minio-root-credentials` | data-services | `MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD` | data MinIO | `k8s-secrets` |
| `api-secrets` | api-gateway | `OPS_DB_PASSWORD`, `MINIO_ACCESS_KEY`, `MINIO_SECRET_KEY`, `APP_PII_KEKS`, `APP_PII_HMAC_KEY` | Loan API, decision recorder | `k8s-secrets` |
| `audit-secrets` | api-gateway | `verifier-dsn` | audit verification job | |
| `cdc-db-secrets` | data-services | `CDC_DB_PASSWORD` | Debezium | `k8s-cdc` |
| `model-serving-minio-credentials` | model-serving | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | serving MinIO root | `k8s-model-serving` |
| `feast-registry-reader` | kserve | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | scoring, read-only on `feast-registry` | `k8s-model-buckets` |
| `feast-registry-writer` | feature-registry | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Feast apply job and stream, read and write on `feast-registry` only | `k8s-model-buckets` |
| `triton-models-reader` | model-serving | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Triton, read-only on `triton-models` | `k8s-model-buckets` |
| `promoter-storage-writer` | model-serving | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | promoter, read and write on `triton-models` and `model-bundles` only | `k8s-model-buckets` |
| `model-bundles-reader` | kserve | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | scoring and the monitoring job, read-only on `model-bundles` | `k8s-model-buckets` |
| `monitoring-clickhouse-reader` | kserve | `CLICKHOUSE_USER`, `CLICKHOUSE_PASSWORD` | monitoring job, read-only on `application_mart` | not created yet |
| `keycloak-admin`, `keycloak-db-credentials`, `keycloak-clients` | identity | admin password, DB password, client secrets | Keycloak | `k8s-identity-secrets` |
| `portal-secrets` | portals | `staff-portal`, `applicant-portal` | the two portals | `k8s-portals` |

## Places where a secret passes through something that is not a Secret

These work, but a secret ends up in a ConfigMap or a rendered file. They are the first things to fix when a real secret manager arrives.

1. **Feast has its own registry users** (`feast-registry-reader`, `feast-registry-writer`), limited to the `feast-registry` bucket, so no workload outside `model-serving` holds the serving MinIO root credentials. The old bento builder ConfigMap and the `dockerhub-creds` Secret are gone with the Docker-based serving flow.
2. **`platform/storage/operational-db/05-pgbouncer-config.yaml.template`** is rendered with the database password and its md5 hash into a ConfigMap. PgBouncer's `userlist` belongs in a Secret.
3. **MinIO and MLflow `values.internal.yaml`** carry `<set-via-MINIO_*>` for Helm. Helm stores release values in a Secret, which is acceptable, but the keys should come from an existing Secret (`auth.existingSecret`).

## Using a real secret manager

Kubernetes documents two ways to keep secrets outside the cluster's own store: a Secrets Store CSI Driver that mounts them from an external store, or syncing them into ordinary Secrets from one. Both leave the pod manifests unchanged, because pods already read named Secrets.

For this repository the smallest change is an operator that creates the Secrets above from the cloud provider's secret manager (External Secrets Operator is the common choice; the sources in the project notebook name it and the CSI driver, but do not compare them). Then:

- `make k8s-secrets` and the other `kubectl create secret` lines go away for that environment.
- Each environment overlay in `platform/environments/` declares which external entries feed which Secret. The Secret names and keys in the table above stay the same.
- Items 1 and 2 above are fixed first, because they currently bypass Secrets entirely.
- Rotation then becomes a change in the secret manager. A pod only sees a new value after it restarts, unless the secret is mounted as a file.

This part is a design. Nothing here has been run against a cluster or a secret manager.

Keys, certificates and compromise recovery: [key management](key-management.md), [runbook](key-compromise-runbook.md), [NIST mapping](nist-control-mapping.md).
