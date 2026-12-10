#!/usr/bin/env python3
"""Record and reconcile bounded, repo-local broker fault drill evidence.

Expected IDs are supplied as a JSON array or one ID per line. Evidence is an
append-only JSONL file with one submission result per record.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from typing import Any

EXPECTED_SUBMISSIONS = 12
UNSAFE_FALLBACK_REASONS = {"scoring_unavailable", "features_incomplete"}
TERMINAL_STATUSES = {"approved", "rejected", "manual_review"}


class EvidenceError(ValueError):
    """Raised when evidence is malformed or fails strict reconciliation."""


def _read_expected(path: Path) -> list[str]:
    raw = path.read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = [line.strip() for line in raw.splitlines() if line.strip()]
    if not isinstance(data, list) or any(not isinstance(item, str) or not item for item in data):
        raise EvidenceError("expected IDs must be a JSON string array or non-empty lines")
    if len(data) != EXPECTED_SUBMISSIONS:
        raise EvidenceError(f"expected exactly {EXPECTED_SUBMISSIONS} IDs; got {len(data)}")
    if len(set(data)) != len(data):
        raise EvidenceError("expected ID list contains duplicates")
    return data


def append_submission(path: Path, record: dict[str, Any]) -> None:
    """Append and fsync one submission result so it survives process exit."""
    _validate_record(record)
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        with os.fdopen(fd, "ab", closefd=True) as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        # fdopen owns the descriptor once constructed.
        raise


def _validate_record(record: Any) -> None:
    if not isinstance(record, dict):
        raise EvidenceError("each evidence line must be a JSON object")
    if not isinstance(record.get("application_id"), str) or not record["application_id"]:
        raise EvidenceError("record requires a non-empty application_id")
    if not isinstance(record.get("status"), str) or not record["status"]:
        raise EvidenceError("record requires a non-empty status")
    if "score" in record and record["score"] is not None and (
        isinstance(record["score"], bool) or not isinstance(record["score"], (int, float))
    ):
        raise EvidenceError("score must be numeric or null")
    if record.get("score") is not None and not math.isfinite(record["score"]):
        raise EvidenceError("score must be finite")
    reasons = record.get("reasons", [])
    if not isinstance(reasons, list) or any(not isinstance(reason, str) for reason in reasons):
        raise EvidenceError("reasons must be a list of strings")


def reconcile(expected_ids: list[str], evidence_path: Path) -> dict[str, Any]:
    """Require a one-to-one ID match and reject unsafe approval evidence."""
    if len(expected_ids) != EXPECTED_SUBMISSIONS or len(set(expected_ids)) != EXPECTED_SUBMISSIONS:
        raise EvidenceError(f"expected exactly {EXPECTED_SUBMISSIONS} unique IDs")
    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(evidence_path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
            _validate_record(record)
        except (json.JSONDecodeError, EvidenceError) as exc:
            raise EvidenceError(f"invalid evidence at line {line_number}: {exc}") from exc
        records.append(record)

    seen: set[str] = set()
    duplicates: set[str] = set()
    for record in records:
        app_id = record["application_id"]
        if app_id in seen:
            duplicates.add(app_id)
        seen.add(app_id)
    expected, actual = set(expected_ids), {record["application_id"] for record in records}
    missing, unexpected = sorted(expected - actual), sorted(actual - expected)
    unsafe = []
    for record in records:
        if record["status"].lower() not in TERMINAL_STATUSES:
            raise EvidenceError(
                f"nonterminal status for {record['application_id']}: {record['status']}"
            )
        if record["status"].lower() != "approved":
            continue
        reasons = set(record.get("reasons", []))
        if record.get("score") is None or reasons & UNSAFE_FALLBACK_REASONS:
            unsafe.append(record["application_id"])

    result = {
        "expected": len(expected_ids),
        "records": len(records),
        "missing_ids": missing,
        "unexpected_ids": unexpected,
        "duplicate_ids": sorted(duplicates),
        "unsafe_approval_ids": sorted(set(unsafe)),
    }
    if missing or unexpected or duplicates or unsafe or len(records) != len(expected_ids):
        raise EvidenceError(json.dumps({"result": "FAIL", **result}, sort_keys=True))
    return {"result": "PASS", **result}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    submit = commands.add_parser("submit", help="durably append one submission result")
    submit.add_argument("--evidence", type=Path, required=True)
    submit.add_argument("--application-id", required=True)
    submit.add_argument("--status", required=True)
    submit.add_argument("--score", type=float)
    submit.add_argument("--reason", action="append", default=[])
    check = commands.add_parser("reconcile", help="strictly reconcile the 12 expected IDs")
    check.add_argument("--expected-ids", type=Path, required=True)
    check.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "submit":
            append_submission(
                args.evidence,
                {"application_id": args.application_id, "status": args.status,
                 "score": args.score, "reasons": args.reason},
            )
            return 0
        print(json.dumps(reconcile(_read_expected(args.expected_ids), args.evidence), sort_keys=True))
        return 0
    except (EvidenceError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
