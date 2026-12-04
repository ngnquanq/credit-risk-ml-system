#!/usr/bin/env bash
# Provision everything the ops-db backup needs, idempotently, and print no secret:
#   - Postgres role backup_reader (LOGIN, pg_read_all_data, no write rights) and Secret ops-db-backup-db (PGUSER, PGPASSWORD)
#   - MinIO bucket ops-db-backups with a lifecycle rule that expires objects after OPS_DB_BACKUP_RETENTION_DAYS (default 14)
#   - MinIO user ops-db-backup-writer (put only) and Secret ops-db-backup-writer-credentials
#   - MinIO user ops-db-backup-reader (list and get only) and Secret ops-db-restore-reader-credentials (used by the restore drill)
# The Postgres superuser and the MinIO root account are used only inside their own pods (their own environment), the same way
# make k8s-audit and scripts/lab/snapshot_writer.sh do. Generated passwords live only in shell variables: they reach kubectl
# on stdin (never on a command line, never in a file) and are not echoed.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
ns="${OPS_DB_NAMESPACE:-data-services}"
pg_pod="${OPS_DB_POD:-ops-postgres-0}"
minio_deploy="${OPS_DB_MINIO_DEPLOY:-data-minio-server}"
days="${OPS_DB_BACKUP_RETENTION_DAYS:-14}"
dir="$root/platform/storage/operational-db/backup"
case "$days" in ''|*[!0-9]*) echo "OPS_DB_BACKUP_RETENTION_DAYS must be a whole number of days" >&2; exit 2;; esac

# one password per identity: reused from the Secret when it exists, generated otherwise
password_for() { # secret key
  if kubectl -n "$ns" get secret "$1" >/dev/null 2>&1; then
    kubectl -n "$ns" get secret "$1" -o "jsonpath={.data.$2}" | base64 -d
  else
    head -c 36 /dev/urandom | base64 | tr -d '/+=\n' | head -c 32
  fi
}
pg_pw="$(password_for ops-db-backup-db PGPASSWORD)"
w_pw="$(password_for ops-db-backup-writer-credentials AWS_SECRET_ACCESS_KEY)"
r_pw="$(password_for ops-db-restore-reader-credentials AWS_SECRET_ACCESS_KEY)"
store() { # secret access-key-id password
  printf '%s' "$3" | kubectl -n "$ns" create secret generic "$1" --from-literal="$4"="$2" \
    --from-file="$5"=/dev/stdin --dry-run=client -o yaml | kubectl -n "$ns" apply -f - >/dev/null
}

# 1. database role (the password arrives as the first stdin line, the SQL follows from the repo file)
{ printf '%s\n' "$pg_pw"; cat "$dir/backup-role.sql"; } | kubectl -n "$ns" exec -i "$pg_pod" -- sh -c '
  IFS= read -r pw
  exec psql -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres -v pw="$pw"'
echo "role backup_reader ready"
store ops-db-backup-db backup_reader "$pg_pw" PGUSER PGPASSWORD

# 2. MinIO: policies by file, passwords by stdin, root only from the pod's own environment
for p in writer reader; do
  kubectl -n "$ns" exec -i "deploy/$minio_deploy" -- sh -c "cat > /tmp/ops-db-$p-policy.json" < "$dir/$p-policy.json"
done
printf '%s\n%s\n' "$w_pw" "$r_pw" | kubectl -n "$ns" exec -i "deploy/$minio_deploy" -- env DAYS="$days" sh -c '
  set -e
  export MC_CONFIG_DIR="$(mktemp -d)"
  IFS= read -r wpw; IFS= read -r rpw
  mc alias set local http://localhost:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
  mc mb --ignore-existing local/ops-db-backups >/dev/null
  mc ilm rule remove --all --force local/ops-db-backups >/dev/null 2>&1 || true
  mc ilm rule add --expire-days "$DAYS" local/ops-db-backups >/dev/null
  mc admin policy create local ops-db-backup-writer /tmp/ops-db-writer-policy.json >/dev/null
  mc admin policy create local ops-db-backup-reader /tmp/ops-db-reader-policy.json >/dev/null
  mc admin user add local ops-db-backup-writer "$wpw" >/dev/null
  mc admin user add local ops-db-backup-reader "$rpw" >/dev/null
  mc admin policy attach local ops-db-backup-writer --user ops-db-backup-writer >/dev/null 2>&1 || true
  mc admin policy attach local ops-db-backup-reader --user ops-db-backup-reader >/dev/null 2>&1 || true
  mc admin user info local ops-db-backup-writer | grep -E "PolicyName|Status"
  mc admin user info local ops-db-backup-reader | grep -E "PolicyName|Status"
  mc ilm rule ls local/ops-db-backups | grep -iE "expir|days|status" | head -3'
store ops-db-backup-writer-credentials ops-db-backup-writer "$w_pw" AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY
store ops-db-restore-reader-credentials ops-db-backup-reader "$r_pw" AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY
echo "ops-db backup access ready: bucket ops-db-backups, retention ${days} days; Secrets ops-db-backup-db, ops-db-backup-writer-credentials, ops-db-restore-reader-credentials in $ns"
