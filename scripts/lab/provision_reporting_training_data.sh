#!/usr/bin/env bash
# Lab only. Seed the reporting publisher with the champion's original training CSV.
set -euo pipefail
source_file="${1:?usage: provision_reporting_training_data.sh path/to/complete_feature_dataset.csv}"
[[ -s "$source_file" ]] || { echo "Training CSV is missing or empty" >&2; exit 1; }
context="${REPORTING_KUBE_CONTEXT:-mlops}"
namespace="${REPORTING_NAMESPACE:-kserve}"
claim=reporting-training-data
pod="reporting-training-data-seed-$(openssl rand -hex 4)"
k() { kubectl --context "$context" -n "$namespace" "$@"; }
image="$(k get cronjob reporting-publish -o jsonpath='{.spec.jobTemplate.spec.template.spec.containers[0].image}')"
[[ -n "$image" ]]
k apply --server-side --field-manager=crs-reporting-bootstrap -f - <<YAML
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: $claim
spec:
  accessModes: [ReadWriteOnce]
  resources:
    requests:
      storage: 1Gi
YAML

cleanup() { k delete pod "$pod" --ignore-not-found --wait=false >/dev/null; }
trap cleanup EXIT
k create -f - <<YAML
apiVersion: v1
kind: Pod
metadata:
  name: $pod
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  securityContext:
    runAsNonRoot: true
    runAsUser: 10001
    runAsGroup: 10001
    fsGroup: 10001
    seccompProfile: {type: RuntimeDefault}
  containers:
    - name: seed
      image: $image
      imagePullPolicy: IfNotPresent
      command: [sleep, "600"]
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities: {drop: [ALL]}
      volumeMounts:
        - {name: training-data, mountPath: /data}
  volumes:
    - name: training-data
      persistentVolumeClaim: {claimName: $claim}
YAML
k wait --for=condition=Ready "pod/$pod" --timeout=120s
k exec -i "$pod" -- sh -ec '
  umask 077
  tmp=$(mktemp /data/.training.XXXXXXXX)
  trap '\''rm -f "$tmp"'\'' EXIT
  cat > "$tmp"
  test "$(sha256sum "$tmp" | cut -d " " -f1)" = "$1"
  if test -e /data/complete_feature_dataset.csv; then
    cmp -s "$tmp" /data/complete_feature_dataset.csv ||
      { echo "The PVC already contains a different training snapshot" >&2; exit 1; }
  else
    mv "$tmp" /data/complete_feature_dataset.csv
  fi
' sh "$(shasum -a 256 "$source_file" | cut -d ' ' -f1)" <"$source_file"
k patch cronjob reporting-publish --type=strategic --patch-file=/dev/stdin <<YAML
spec:
  jobTemplate:
    spec:
      template:
        spec:
          containers:
            - name: publish
              env:
                - name: REPORTING_TRAINING_DATA
                  value: /data/complete_feature_dataset.csv
              volumeMounts:
                - {name: training-data, mountPath: /data, readOnly: true}
          volumes:
            - name: training-data
              persistentVolumeClaim: {claimName: $claim, readOnly: true}
YAML
