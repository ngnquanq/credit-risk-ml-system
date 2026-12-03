"""Write one key-operation event to the audit trail. Run inside the API pod (it has the audit writer URL):
kubectl exec -i deploy/api-service -- python - ACTION KEY_IDS SHA256 [COUNTS_JSON] < emit_key_audit.py
Only ids, a digest and counts are accepted; key material cannot pass the key_events checks."""
import asyncio
import json
import os
import sys

sys.path.insert(0, "/app")
from audit.key_events import key_operation_event, record_key_operation  # noqa: E402

action, ids, sha = sys.argv[1], [i for i in sys.argv[2].split(",") if i], sys.argv[3]
counts = json.loads(sys.argv[4]) if len(sys.argv) > 4 else None
url = os.environ.get("APP_AUDIT_DATABASE_URL")
if not url:
    sys.exit("APP_AUDIT_DATABASE_URL is not set in this pod")
who = os.environ.get("KEY_OPERATOR", "operator")
event = key_operation_event(action, actor=f"ops:{who}", key_ids=ids, ciphertext_sha256=sha, counts=counts)
asyncio.run(record_key_operation(url, event))
print(json.dumps({"audit": action, "key_ids": ids}))
