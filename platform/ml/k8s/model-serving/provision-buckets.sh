# Runs inside the serving-minio pod (its mc client and root credentials), fed on stdin after the TR_/BR_/PW_/FR_/FW_ variables.
# Idempotent. Read-only users for Triton (triton-models), scoring (model-bundles) and scoring's Feast registry reads; a read-write user for the Feast jobs (feast-registry only). The promoter writes both model buckets, never deletes.
set -eu
MC=$(command -v mc || echo /opt/bitnami/minio-client/bin/mc)
$MC alias set local http://localhost:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
for b in feast-registry triton-models model-bundles; do $MC mb --ignore-existing "local/$b" >/dev/null; done
policy() { # name, actions, buckets...
  name=$1; actions=$2; shift 2
  res=""; for b in "$@"; do res="$res\"arn:aws:s3:::$b\",\"arn:aws:s3:::$b/*\","; done
  printf '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":[%s],"Resource":[%s]}]}' "$actions" "${res%,}" > "/tmp/$name.json"
  $MC admin policy create local "$name" "/tmp/$name.json" >/dev/null
}
policy triton-models-read '"s3:GetObject","s3:ListBucket"' triton-models
policy model-bundles-read '"s3:GetObject","s3:ListBucket"' model-bundles
policy feast-registry-read '"s3:GetObject","s3:ListBucket"' feast-registry
policy feast-registry-write '"s3:GetObject","s3:PutObject","s3:DeleteObject","s3:ListBucket"' feast-registry
policy promoter-write '"s3:GetObject","s3:PutObject","s3:ListBucket"' triton-models model-bundles
user() { $MC admin user add local "$1" "$2" >/dev/null; $MC admin policy attach local "$3" --user "$1" >/dev/null 2>&1 || true; }
user "$TR_AK" "$TR_SK" triton-models-read
user "$BR_AK" "$BR_SK" model-bundles-read
user "$PW_AK" "$PW_SK" promoter-write
user "$FR_AK" "$FR_SK" feast-registry-read
user "$FW_AK" "$FW_SK" feast-registry-write
