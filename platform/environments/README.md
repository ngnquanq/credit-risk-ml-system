# Environments (ADR-0011)

Kustomize overlays for the identity and portals planes and the decision recorder. They are not the deployment path of the whole system: the Makefile targets deploy the rest, and the two AWS targets live in [`platform/targets/`](../targets) ([ADR-0020](../../docs/adr/0020-two-deployment-targets-one-trunk.md)). The environment model itself (dev and test are one lab machine with Minikube and the AWS Emulator, prod is real AWS) is in [ADR-0021](../../docs/adr/0021-environments-dev-test-on-aws-emulator-prod-on-aws.md) and [environments](../../docs/architecture/environments.md); it is not expressed as overlays here. Secrets are never here; overlays reference Secret names created by `make k8s-secrets`, `make k8s-identity-secrets` and `make k8s-portals`.

| Overlay | What it contains |
|---|---|
| `dev/` | Keycloak (namespace, database, StatefulSet, certificate), both portals, the `identity` namespace config and the decision recorder. One replica for Keycloak and each portal, local `dev` image tags |
| `uat/` | A release-candidate template: the same resources, public hosts under `*.uat.credit.local`, images pinned by digest. The digests are placeholders (`sha256:000...`) until a release candidate sets them (E16). Run `python scripts/check-release-digests.py` before any apply; it fails while a placeholder remains, an image has no valid digest or an image uses a mutable tag |

Neither overlay changes namespaces; the `uat-*` namespaces described in E16 are not implemented here.

Status: written, not applied by any make target or script. The `resources` list names single files outside the overlay folder (`../../foundation/identity/*.yaml`), so the overlays render only with `kubectl kustomize --load-restrictor LoadRestrictionsNone platform/environments/dev` (same for `uat`); a plain `kubectl kustomize` refuses them.

## UAT image publication

Build the applicant and staff images from the release candidate using the [portal build commands](../../README.md#lab-cluster-minikube), on a builder for the UAT node architecture. Set `PORTAL_PUSH_REGISTRY` to the host-accessible endpoint of the registry that UAT pulls from as `docker-registry.model-serving.svc:5000`. Set `RELEASE_TAG` to the candidate version and publish both images.

```bash
set -e
for app in applicant staff; do
  image="crs-${app}-portal"
  published="${PORTAL_PUSH_REGISTRY:?set the UAT registry}/$image:${RELEASE_TAG:?set the candidate version}"
  docker tag "$image:dev" "$published"
  docker push "$published"
done
```

Require a successful push for each image and record the manifest digest reported by each push. Publish the matching decision-recorder consumer image to the repository specified by the UAT overlay and collect its manifest digest as well. Add the candidate revision, image names and all three digests to the [release evidence](../../docs/release/checklist.md). Set the three digest fields in the candidate's `platform/environments/uat/kustomization.yaml` from that evidence.

Render and inspect the selected overlay before applying it. `make check-release-digests` fails while the overlay carries placeholder (all-zero) digests, an image without a valid `sha256` digest or a mutable tag, so run it first:

```bash
make check-release-digests
kubectl kustomize --load-restrictor LoadRestrictionsNone platform/environments/uat
```

Check the applicant portal, staff portal and decision-recorder container images in the rendered workloads. Each must use its expected pull repository and match the published, nonzero `sha256` manifest digest from the candidate. A zero placeholder or a digest absent from the publication evidence blocks deployment. Record the deployed image IDs and both portal rollout results with the UAT evidence.
