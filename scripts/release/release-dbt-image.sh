#!/usr/bin/env bash
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"

REPOSITORY="${DBT_IMAGE_REPOSITORY:-ngnquanq/dbt-clickhouse}"
TAG="${DBT_RELEASE_TAG:-$(python3 scripts/release/dbt-image-tag.py)}"
python3 scripts/release/dbt-image-tag.py "$TAG" >/dev/null
IMAGE="${REPOSITORY}:${TAG}"

docker build --pull -f ml_data_mart/Dockerfile -t "$IMAGE" ml_data_mart
PUSH_OUTPUT="$(docker push "$IMAGE" 2>&1)" || {
  printf '%s\n' "$PUSH_OUTPUT" >&2
  exit 1
}
printf '%s\n' "$PUSH_OUTPUT"
PUSH_DIGEST="$(printf '%s\n' "$PUSH_OUTPUT" | grep -Eo 'sha256:[a-f0-9]{64}' | tail -n 1 || true)"
if [[ ! "$PUSH_DIGEST" =~ ^sha256:[a-f0-9]{64}$ ]]; then
  printf 'docker push did not return a valid sha256 manifest digest\n' >&2
  exit 1
fi

OVERLAY_DIR="platform/analytics/data-warehouse/dbt/prod/release-image"
mkdir -p "$OVERLAY_DIR"
cat > "$OVERLAY_DIR/kustomization.yaml" <<EOF
apiVersion: kustomize.config.k8s.io/v1alpha1
kind: Component
images:
  - name: dbt-clickhouse
    newName: ${REPOSITORY}
    newTag: ${TAG}
    digest: ${PUSH_DIGEST}
EOF
printf 'Published lookup tag: %s\n' "$IMAGE"
printf 'Immutable image reference: %s@%s\n' "$IMAGE" "$PUSH_DIGEST"
printf 'Registry digest: %s\n' "$PUSH_DIGEST"
printf 'Render with: kubectl kustomize --load-restrictor LoadRestrictionsNone platform/analytics/data-warehouse/dbt/prod\n'
