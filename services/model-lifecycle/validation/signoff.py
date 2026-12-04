"""Record one dual-key sign-off on a registered model version (ADR-0026).

    python -m validation.signoff --version 7 --stage model_validation --by <name> [--decision approved|rejected]

Writes the model version tags ``signoff.<stage>`` (``approved@<UTC time>``) and ``signoff.<stage>.by``. A stage that
already carries a sign-off is refused: a signature is never overwritten. The signer may not be the run's own author.
Each outcome is printed as one JSON audit event on stdout. When ``--audit-dsn`` or ``AUDIT_DB_DSN`` /
``AUDIT_DATABASE_URL`` is set, the same outcome is also appended to the E13 hash-chained ``audit_event`` table using
the canonical chain format verified by ``audit.verify_job``.
Environment: ``MLFLOW_TRACKING_URI``, ``MLFLOW_MODEL_NAME`` (default ``credit_risk_model``), ``AUDIT_DB_DSN``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from typing import Callable, Optional

from validation.gate import AUTHOR_TAGS, DEV_STAGE, RISK_STAGE, VALIDATION_STAGE

STAGES = (DEV_STAGE, VALIDATION_STAGE, RISK_STAGE, "post_implementation_review")
DECISIONS = ("approved", "rejected")
_AUDIT_GENESIS_HASH = bytes(32)
_AUDIT_LOCK_KEY = 4242


class SignoffError(Exception):
    pass


def _canonical_json(record: dict) -> bytes:
    return json.dumps(record, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False).encode()


def _chain_hash(prev_hash: bytes, record: dict) -> bytes:
    return hashlib.sha256(prev_hash + _canonical_json(record)).digest()


def build_audit_record(event: dict, occurred_at: Optional[datetime] = None) -> dict:
    """Shape a sign-off CLI event into the exact E13 ``audit_event`` payload."""
    instant = (occurred_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    recorded = event.get("event") == "model.signoff_recorded"
    details = {
        "model": str(event.get("model", "")),
        "version": str(event.get("version", "")),
        "stage": str(event.get("stage", "")),
    }
    if "decision" in event:
        details["decision"] = str(event["decision"])
    if "at" in event:
        details["signed_at"] = str(event["at"])
    if "reason" in event:
        details["reason"] = str(event["reason"])
    actor = str(event.get("by", "")).strip() or "unknown"
    stage = str(event.get("stage", "")).strip()
    return {
        "actor_sub": actor[:64],
        "actor_realm": "staff",
        "actor_roles": [stage] if stage else [],
        "action": str(event.get("event", "model.signoff"))[:48],
        "resource_type": "model_version",
        "resource_id": f"{event.get('model', '')}:{event.get('version', '')}"[:64],
        "outcome": "allowed" if recorded else "denied",
        "trace_id": None,
        "details": details,
        "occurred_at": instant.isoformat(),
    }


def append_audit_event(
    dsn: str,
    event: dict,
    *,
    occurred_at: Optional[datetime] = None,
    connect: Optional[Callable[[str], object]] = None,
) -> bytes:
    """Append a sign-off event to the E13 hash-chained ``audit_event`` table and return its hash."""
    if connect is None:
        import psycopg

        connect = psycopg.connect
    data = build_audit_record(event, occurred_at=occurred_at)
    ts = datetime.fromisoformat(data["occurred_at"])
    with connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (_AUDIT_LOCK_KEY,))
        cur.execute("SELECT hash FROM audit_event ORDER BY id DESC LIMIT 1")
        row = cur.fetchone()
        prev_hash = bytes(row[0]) if row is not None and row[0] is not None else _AUDIT_GENESIS_HASH
        row_hash = _chain_hash(prev_hash, data)
        cur.execute(
            "INSERT INTO audit_event (occurred_at, actor_sub, actor_realm, actor_roles, action, "
            "resource_type, resource_id, outcome, trace_id, details, prev_hash, hash) VALUES "
            "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)",
            (
                ts,
                data["actor_sub"],
                data["actor_realm"],
                data["actor_roles"],
                data["action"],
                data["resource_type"],
                data["resource_id"],
                data["outcome"],
                data["trace_id"],
                json.dumps(data["details"]),
                prev_hash,
                row_hash,
            ),
        )
    return row_hash


def record(client, model: str, version: str, stage: str, by: str, decision: str = "approved",
           now: Optional[Callable[[], datetime]] = None) -> dict:
    """Write the tags and return the audit event; raises SignoffError when the sign-off is not allowed."""
    if stage not in STAGES:
        raise SignoffError(f"unknown stage {stage!r}; one of {', '.join(STAGES)}")
    if decision not in DECISIONS:
        raise SignoffError(f"decision must be one of {', '.join(DECISIONS)}")
    signer = (by or "").strip()
    if not signer:
        raise SignoffError("--by must name the signer")
    mv = client.get_model_version(model, version)
    tags = dict(getattr(mv, "tags", None) or {})
    if str(tags.get(f"signoff.{stage}", "")).strip():
        raise SignoffError(f"signoff.{stage} is already recorded on version {version}")
    run_tags = dict(client.get_run(mv.run_id).data.tags)
    authors = {str(run_tags.get(k.removeprefix("run."), "")).strip().lower() for k in AUTHOR_TAGS} - {""}
    if signer.lower() in authors:
        raise SignoffError("the run's own author cannot sign off its model")
    others = {tags.get(f"signoff.{s}.by", "").strip().lower() for s in STAGES if s != stage} - {""}
    if signer.lower() in others:
        raise SignoffError("this person already signed another stage of this version; sign-offs need different people")
    stamp = (now or (lambda: datetime.now(timezone.utc)))().strftime("%Y-%m-%dT%H:%M:%SZ")
    client.set_model_version_tag(model, version, f"signoff.{stage}.by", signer)
    client.set_model_version_tag(model, version, f"signoff.{stage}", f"{decision}@{stamp}")
    return {"event": "model.signoff_recorded", "model": model, "version": str(version), "stage": stage,
            "decision": decision, "by": signer, "at": stamp}


def main(
    argv: Optional[list] = None,
    client=None,
    audit_sink: Optional[Callable[[dict], object]] = None,
) -> int:
    ap = argparse.ArgumentParser(prog="python -m validation.signoff", description=__doc__.split("\n")[0])
    ap.add_argument("--version", required=True)
    ap.add_argument("--stage", required=True, choices=STAGES)
    ap.add_argument("--by", required=True, help="the signer's name or staff id")
    ap.add_argument("--decision", default="approved", choices=DECISIONS)
    ap.add_argument("--model", default=os.getenv("MLFLOW_MODEL_NAME", "credit_risk_model"))
    ap.add_argument(
        "--audit-dsn",
        default=os.getenv("AUDIT_DB_DSN") or os.getenv("AUDIT_DATABASE_URL"),
        help="optional PostgreSQL DSN for the E13 hash-chained audit database",
    )
    a = ap.parse_args(argv)
    if client is None:
        from mlflow import MlflowClient

        client = MlflowClient()
    publish = audit_sink or ((lambda ev: append_audit_event(a.audit_dsn, ev)) if a.audit_dsn else None)
    try:
        event = record(client, a.model, a.version, a.stage, a.by, a.decision)
    except SignoffError as exc:
        refused = {"event": "model.signoff_refused", "model": a.model, "version": a.version,
                   "stage": a.stage, "by": a.by, "reason": str(exc)}
        if publish is not None:
            publish(refused)
        print(json.dumps(refused))
        return 1
    if publish is not None:
        publish(event)
    print(json.dumps(event))
    return 0


if __name__ == "__main__":
    sys.exit(main())
