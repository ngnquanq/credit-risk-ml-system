# CI security gate

The `Security Gate` workflow runs on changes to `master`, pull requests into
`master`, a weekly schedule, and manual dispatch. It gives the repository a
repeatable security baseline across source, dependencies, deployment inputs,
container images, and the loan API surface.

## Coverage and build policy

| Job | Threat addressed | Scope | Build behavior |
| --- | --- | --- | --- |
| Secrets | Leaked credentials and tokens | Gitleaks default rules over the complete Git history | Any finding fails |
| SAST | Insecure code, embedded secrets, unsafe Dockerfiles, and Kubernetes patterns | Semgrep rulesets `p/python`, `p/secrets`, `p/dockerfile`, and `p/kubernetes`; Bandit over first-party Python | Semgrep findings fail. Bandit fails at medium severity or higher with high confidence. Semgrep uploads SARIF. |
| Dependencies | Exploitable third-party packages | Every first-party service requirements file and the locked portal pnpm workspace | Any known Python advisory or high/critical production npm advisory fails unless a current, documented Python exception exists. |
| IaC | Privileged workloads, node exposure, mutable images, root execution, and unnecessary service-account tokens | First-party manifests, Kustomize inputs, and Dockerfiles; vendored operators and charts are excluded | Privileged containers, any `hostPath`, latest or missing image tags, root execution, and unnecessary token automount fail. Other KubeLinter and Checkov findings report through SARIF while the baseline is remediated. |
| Images | Vulnerable deployable artifacts and missing component provenance | Every first-party Dockerfile; the portal image is built for both applications | Build failures and critical vulnerabilities fail. High vulnerabilities report in SARIF. Each image produces a CycloneDX SBOM artifact. |
| DAST | Runtime web flaws, unsafe headers, and API behavior exposed by the contract | The loan API routes imported from `contracts/openapi/loan-api.json` into OWASP ZAP | Report-only. The job uses a test-only lifespan because production startup requires PostgreSQL and object storage. Make it blocking after CI supplies those services and seeded authorization data. |

ZAP runs without a bearer token, so protected operations currently exercise
their unauthenticated response surface. Add seeded test identities and an
authentication context before treating the DAST job as complete route coverage.

SARIF uploads are skipped for pull requests from forks because GitHub removes
the write permission from their workflow token. The scanners still run and
their exit codes still gate the pull request.

## IaC enforcement and deferral

The hard IaC policy is intentionally short. KubeLinter enforces no privileged
containers, no `hostPath` in pod templates, fixed image tags, and non-root
workloads. A schema-independent manifest check rejects `hostPath` in every
Kubernetes object, including persistent volumes. Checkov enforces the
corresponding Kubernetes controls, unnecessary service-account token
automount, and non-root, versioned Docker images.

Resource limits, probes, read-only root filesystems, capability reduction,
health checks, and other scanner recommendations remain report-only. This is a
baseline decision, not an assertion that those findings are safe. Promote a
check into the hard list after its current findings are fixed.

Vendored Kubeflow, KServe, Knative, Model Registry, bundle-storage, KubeRay,
and observability chart roots are excluded. The vendored dependency and
template directories inside training storage are also excluded while its owned
raw MetalLB manifests remain in scope. Assess upstream chart changes when their
pinned version is updated.

## Triage

Start with the exact rule, advisory, package, file, image layer, or endpoint in
the job log and SARIF result. Confirm that the affected input is first-party and
reproduce with the same pinned tool version. Prefer upgrading a dependency,
changing the unsafe code or manifest, or rebuilding from a patched base image.
Link the remediation to the alert so that the reason for a change remains
auditable.

Treat a Gitleaks result as a credential incident until proven otherwise. Do not
paste the detected value into an issue or pull request. Revoke or rotate a real
credential, remove it from current files and Git history as appropriate, and
then rerun the full-history scan.

For image findings, inspect both the package and the image layer that introduced
it. A finding with no upstream fix is reported but only critical findings block;
reassess it on the weekly run. The SBOM artifact records the components observed
in that exact CI-built image.

## Exceptions and expiry

Python advisory exceptions live in `security/pip-audit-ignore.txt`. Add one
advisory per line in this format:

```text
PYSEC-YYYY-NNN # expires=YYYY-MM-DD reason=why the risk is accepted and tracking issue
```

The workflow rejects malformed entries, missing reasons, invalid dates, and
expired dates before running `pip-audit`. Use the shortest practical expiry and
remove the entry as soon as the package is upgraded.

Gitleaks allowlists belong in `.gitleaks.toml` and must match either a documented
placeholder or a path that is unambiguously a fake test fixture. Never allowlist
a real value. IaC suppressions must be attached to the smallest Kubernetes
object or Dockerfile instruction supported by the scanner and include a reason,
owner, review date, and tracking issue. The current gate has no global Trivy or
Semgrep ignore file; propose one as a reviewed policy change rather than hiding
a finding inline without an expiry trail.

## Local validation

The workflow and scanner configuration files are YAML. Validate them with the
repository Python environment and run `actionlint` when it is available:

```bash
python -c 'import yaml,sys; yaml.safe_load(open(sys.argv[1]))' .github/workflows/security.yml
python -c 'import yaml,sys; yaml.safe_load(open(sys.argv[1]))' .bandit.yml
python -c 'import yaml,sys; yaml.safe_load(open(sys.argv[1]))' .kube-linter.yaml
python -c 'import yaml,sys; yaml.safe_load(open(sys.argv[1]))' .checkov.yaml
actionlint .github/workflows/security.yml
```
