#!/usr/bin/env bash
# LAB ONLY. Free memory on the one-node lab by scaling to 0 what the decision path does not need, and bring it back.
#   slim.sh slim   record the current replicas of each candidate in the ConfigMap lab-slim-state (namespace kube-system), scale to 0
#   slim.sh full   read the ConfigMap, scale each back to its recorded replicas, delete the ConfigMap
#   slim.sh list   print the candidates and their current replicas
# Never touches the decision path: API, scoring, Triton, promoter, Flink, Kafka, databases, Redis, MinIO servers, Feast.
# Idempotent: slim twice keeps the first record (the 0 of the second run is never recorded); full twice does nothing.
# Env: LAB_SLIM_KEEP="jaeger kibana"  names (space separated) to leave running while slimming.
set -euo pipefail
STATE_CM=lab-slim-state
STATE_NS=kube-system
# name | kind | namespace | resource name (or a label selector for the ECK Kibana custom resource)
CANDIDATES=(
  "kafka-ui|deployment|data-services|kafka-ui"
  "minio-console-training|deployment|training-data|training-minio-console"
  "minio-console-registry|deployment|model-registry|minio-console"
  "minio-console-serving|deployment|model-serving|serving-minio-console"
  "jaeger|deployment|observability|jaeger"
  "kibana|kibana|logging|"
)
mode="${1:-list}"

replicas_of() { # kind ns name -> current replicas, or "-" when absent
  local kind="$1" ns="$2" name="$3"
  if [ "$kind" = kibana ]; then
    kubectl -n "$ns" get kibana -o jsonpath='{.items[0].spec.count}' 2>/dev/null || echo "-"
  else
    kubectl -n "$ns" get "$kind" "$name" -o jsonpath='{.spec.replicas}' 2>/dev/null || echo "-"
  fi
}
scale_to() { # kind ns name count
  local kind="$1" ns="$2" name="$3" count="$4"
  if [ "$kind" = kibana ]; then
    for kb in $(kubectl -n "$ns" get kibana -o name 2>/dev/null); do
      kubectl -n "$ns" patch "$kb" --type merge -p "{\"spec\":{\"count\":$count}}" >/dev/null
    done
  else
    kubectl -n "$ns" scale "$kind/$name" --replicas="$count" >/dev/null
  fi
}
recorded() { # key -> recorded replicas or empty
  kubectl -n "$STATE_NS" get cm "$STATE_CM" -o jsonpath="{.data.$1}" 2>/dev/null || true
}
keep() { case " ${LAB_SLIM_KEEP:-} " in *" $1 "*) return 0 ;; *) return 1 ;; esac; }

case "$mode" in
  list)
    for c in "${CANDIDATES[@]}"; do
      IFS='|' read -r key kind ns name <<<"$c"
      printf '%-24s %-10s %s/%s replicas=%s recorded=%s\n' "$key" "$kind" "$ns" "${name:--}" "$(replicas_of "$kind" "$ns" "$name")" "$(recorded "$key")"
    done ;;
  slim)
    kubectl -n "$STATE_NS" get cm "$STATE_CM" >/dev/null 2>&1 || kubectl -n "$STATE_NS" create cm "$STATE_CM" >/dev/null
    for c in "${CANDIDATES[@]}"; do
      IFS='|' read -r key kind ns name <<<"$c"
      keep "$key" && { echo "keep   $key"; continue; }
      cur="$(replicas_of "$kind" "$ns" "$name")"
      [ "$cur" = "-" ] && { echo "absent $key"; continue; }
      if [ -z "$(recorded "$key")" ] && [ "$cur" != 0 ]; then
        kubectl -n "$STATE_NS" patch cm "$STATE_CM" --type merge -p "{\"data\":{\"$key\":\"$cur\"}}" >/dev/null
      fi
      if [ "$cur" != 0 ]; then scale_to "$kind" "$ns" "$name" 0; echo "slim   $key ($cur -> 0)"; else echo "slim   $key (already 0)"; fi
    done ;;
  full)
    kubectl -n "$STATE_NS" get cm "$STATE_CM" >/dev/null 2>&1 || { echo "no record ($STATE_NS/$STATE_CM): nothing to restore"; exit 0; }
    for c in "${CANDIDATES[@]}"; do
      IFS='|' read -r key kind ns name <<<"$c"
      want="$(recorded "$key")"
      [ -z "$want" ] && continue
      scale_to "$kind" "$ns" "$name" "$want"; echo "full   $key (-> $want)"
    done
    kubectl -n "$STATE_NS" delete cm "$STATE_CM" >/dev/null ;;
  *) echo "usage: $0 slim|full|list" >&2; exit 2 ;;
esac
