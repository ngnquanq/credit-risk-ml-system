# Protecting applicant data through review and recovery

An application carries identity data needed for intake and authorized review. The event and reporting paths primarily need application references, decisions and operational evidence. Keeping personal data outside those paths reduces the number of systems that need to read it and limits what can show up in an event replay or dashboard export.

Keycloak and the portals provide role-based access to applicant and staff workflows. The API owns authorization and field-level handling of identity data. TLS protects supported links in transit. Encryption and key management address stored identity data, while scoped access to operational databases and documents constrains which workloads can retrieve it. The deployment target matters: the Minikube lab and AWS production overlays have different security controls and acceptance evidence.

## Recovery must preserve erasure

A database restore can bring back state from before an erasure. The scratch restore drill verified the authoritative audit chain and replayed a synthetic erasure once. A separate MinIO test verified object deletion and exposed a stale database pointer in the deployed API image. The service patch cleared that pointer in a subsequent fixture test. The release evidence item remains open until the patch is rolled out and verified through the normal API path.

An operator needs to check both outcomes: the application reference no longer exposes the document, and the object is actually absent from storage. The restore scope determines whether recovery tests also need to cover document objects.

[Authentication and authorization](../architecture/authn-authz.md) · [Key management](../security/key-management.md) · [Threat model](../security/threat-model.md) · [Erasure decision](../adr/0027-applicant-erasure-by-crypto-shredding.md)
