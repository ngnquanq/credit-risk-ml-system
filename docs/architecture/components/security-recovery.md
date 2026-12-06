# Security, audit and recovery

## Access and network boundaries

Portal identity and workload identity protect different boundaries. API authorization limits case and review actions, while network and transport controls limit service access. Compare each control with the selected deployment target.

[Source or evidence](../authn-authz.md)

## Encryption and credentials

TLS protects configured links. Storage encryption and field-level encryption protect different data paths. Key and secret rotation affect workloads that read wrapped data or authenticate to dependencies. A change in endpoint also requires matching credentials and trust material.

[Source or evidence](../../security/key-management.md)

## Vulnerability management

CI checks credentials, dependencies and infrastructure definitions. Findings and exceptions affect release confidence and require tracking through remediation.

[Source or evidence](../../../.github/workflows/security.yml)

## Audit, restore and erasure

Audit evidence supports reconstruction of sensitive actions. A database restore can reintroduce records erased after the backup. The scratch drill verified targeted replay; storage coverage and rollout of document cleanup have separate evidence.

[Source or evidence](../../03-handoff/current-state.md)

## Recovery boundaries

Identity data, documents and audit history have separate owners. Treat database replay and document deletion as separate checks. A storage key can survive in a database row after the object is removed, as observed in the lab. [Erasure service](../../../services/loan-api/src/erasure/service.py) · [Replay helper](../../../scripts/ops/replay_erasures.py)

## Follow a secret from the backend to the API

1. The [target secret publisher](../../../infra/terraform/targets/eks-oss/put_secrets.py) writes the expected records into AWS Secrets Manager. The Minikube lab uses the emulator endpoint. In production, check the target overlay for the AWS account, provider and workload role.
2. External Secrets Operator reads through the [ClusterSecretStore](../../../platform/foundation/external-secrets/stores/cluster-secret-store.yaml). The base sets the AWS provider, `SecretsManager`, `us-east-1` and a reference to a bootstrap credential Secret. The production overlay is the authority for workload authentication. The emulator’s bootstrap credential enables local testing without production workload identity.
3. The [ExternalSecret mapping](../../../platform/foundation/external-secrets/secret-mappings/external-secrets.yaml) maps properties from `crs/api-gateway/api-secrets` into the namespace-local `api-secrets` object. The mapping refreshes hourly. It names keys, not their values.
4. The [API deployment](../../../services/loan-api/deploy/api/05-api.yaml) reads `OPS_DB_PASSWORD` using `secretKeyRef`. The same pattern supplies separate document-store credentials. The API receives only the configuration it needs. Kubernetes evaluates environment variable references when the container starts.

### Why this boundary exists

The backend stores the credential, the operator reconciles it, and the workload consumes a namespace-local projection. This keeps credential values out of deployment manifests and lets the target change the authentication mechanism. HashiCorp Vault appears in the vendored operator schema as a supported integration. The active store definition selects AWS Secrets Manager. A Vault deployment would need its own provider, authentication and mapping configuration.

### What breaks during rotation

A synchronized Kubernetes Secret does not update an existing container environment. Coordinate changes at the database, broker or object store with the backend update, operator reconciliation and workload rollout. If provider credentials fail, inspect ExternalSecret status before restarting clients. If synchronization succeeds but a pod still fails authentication, verify which credential generation the container loaded. Encryption keys used for existing records require a separate key-retention and restore check.

[Component guide](README.md)
