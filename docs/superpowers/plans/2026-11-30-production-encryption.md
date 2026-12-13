# Production Encryption Implementation Plan

> **Historical.** This is a dated implementation plan. The code and the current documentation are the source of truth; do not follow it as instructions.

**Goal:** Verify protection of sensitive data in transit, at rest, and during key rotation and recovery.

**Architecture:** Enforce transport security at both client and server. Combine field-level PII encryption with KMS-backed storage and scoped workload identities.

**Tech stack:** cert-manager, Kubernetes, AWS KMS, Terraform, PostgreSQL, Kafka, Redis, ClickHouse and S3.

**Spec:** See [threat model](../../security/threat-model.md) and [key management](../../security/key-management.md).

## Global constraints

- Keep POC setup lightweight and use synthetic data for POC verification.
- Keep private keys and credentials out of Git and rendered production values. Distribute public CA bundles separately from credentials.
- Scope production KMS permissions to workload identity and intended keys. Record rotation and recovery evidence without logging credentials or applicant data.

## Implementation and verification

- [ ] Inventory production connections in `platform/config/endpoints`, target overlays and workload manifests. Record client, server, data class, TLS mode, trust source and owner for each sensitive connection. Include ingress upstreams, ClickHouse/dbt/Airflow, MLflow, object storage, Kafka, Redis, databases and CDC.
- [ ] Fix the RDS client and CDC wiring described in `platform/targets/aws-managed/README.md`. Enable hostname and CA validation for each client. Verify a successful connection from the workload and rejection of plaintext, an untrusted CA and a hostname mismatch. Repeat for other sensitive internal paths; stage trust-bundle changes before certificate cutover.
- [ ] Verify deployed encryption and approved key IDs for S3, EBS and persistent volumes, databases, Kafka, Redis, Kubernetes Secrets, snapshots, backups and Terraform state. Inspect shared-target renderings and cloud resource metadata. Include an isolated backup restore with an authorized identity and test denial from an unauthorized identity.
- [ ] Exercise certificate renewal and an application wrapping-key rotation in staging. Encrypt before and after rotation, verify both generations remain readable, then test restart and rollback. Implement and verify a resumable re-wrap process before retiring a wrapping key that still protects records. Test restoration against the retained key material.
- [ ] Add production promotion checks for the verified configurations. Attach the rendered configuration checks, negative transport tests, storage metadata checks, and restore and rotation results to the release evidence. Track deviations with an owner and expiry.

## Review focus

Check for TLS termination followed by an unprotected hop, encryption without hostname verification, existing volumes or snapshots that predate current defaults, and retained records or backups that still require an older key.
