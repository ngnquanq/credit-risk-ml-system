#!/usr/bin/env bash
# Lab use. Dump the stage timestamps of the applications listed in /tmp/submits.jsonl and print the breakdown.
# Needs kubectl on the lab host. Kafka record timestamps are the producer or Debezium time of each record.
set -euo pipefail
TOPICS="$(cd "$(dirname "$0")/../.." && pwd)/contracts/topics/topics.env"
topic() { sed -n "s/^$1=//p" "$TOPICS"; }
K="kubectl exec -n data-services kafka-broker-0 --"
dump() { $K kafka-console-consumer --bootstrap-server localhost:9092 --topic "$1" --from-beginning --timeout-ms 8000 \
  --property print.timestamp=true --property print.value=true 2>/dev/null | sed -E 's/^(CreateTime:[0-9]+)\t?/\1\t/' > "$2"; }
dump "$(topic TOPIC_APPLICATION_CHANGES)" /tmp/cdc.txt
dump "$(topic TOPIC_FEATURE_READY)" /tmp/feature_ready.txt
dump "$(topic TOPIC_SCORING)" /tmp/scoring.txt
IDS=$(python3 -c "import json;print(','.join(\"'%s'\"%json.loads(l)['id'] for l in open('/tmp/submits.jsonl')))")
kubectl exec -n data-services ops-postgres-0 -- sh -c "psql -U \$POSTGRES_USER -d \$POSTGRES_DB -At -F '	' -c \"select a.public_id, a.sk_id_curr, (select string_agg(extract(epoch from l.created_at)::text, ',' order by l.id) from application_status_log l where l.sk_id_curr=a.sk_id_curr and l.status in ('approved','rejected','manual_review')) from loan_applications a where a.public_id in ($IDS)\"" > /tmp/db.tsv
python3 "$(dirname "$0")/e2e_breakdown.py" /tmp/submits.jsonl /tmp/db.tsv /tmp/cdc.txt /tmp/feature_ready.txt /tmp/scoring.txt
