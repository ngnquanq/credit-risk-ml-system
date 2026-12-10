import importlib.util
import json
import math
from pathlib import Path

import pytest


MODULE_PATH = Path(__file__).parents[3] / "scripts/chaos/broker_fault_evidence.py"
SPEC = importlib.util.spec_from_file_location("broker_fault_evidence", MODULE_PATH)
evidence = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(evidence)

EXPECTED = [f"fixture-{index:02d}" for index in range(12)]


def _valid_records():
    return [
        {"application_id": app_id, "status": "manual_review", "score": None, "reasons": []}
        for app_id in EXPECTED
    ]


def _write(path, records):
    path.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")


@pytest.mark.parametrize("status", ["submitted", "in_progress"])
def test_reconcile_rejects_nonterminal_status(tmp_path, status):
    records = _valid_records()
    records[0]["status"] = status
    path = tmp_path / "evidence.jsonl"
    _write(path, records)

    with pytest.raises(evidence.EvidenceError, match="nonterminal status"):
        evidence.reconcile(EXPECTED, path)


@pytest.mark.parametrize("score", [math.nan, math.inf, -math.inf])
def test_reconcile_rejects_nonfinite_score(tmp_path, score):
    records = _valid_records()
    records[0]["score"] = score
    path = tmp_path / "evidence.jsonl"
    _write(path, records)

    with pytest.raises(evidence.EvidenceError, match="score must be finite"):
        evidence.reconcile(EXPECTED, path)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda rows: rows.__setitem__(11, dict(rows[0])), "duplicate_ids"),
        (lambda rows: rows.pop(), '"missing_ids"'),
        (
            lambda rows: rows[0].update(status="approved", score=None),
            "unsafe_approval_ids",
        ),
    ],
)
def test_reconcile_rejects_duplicate_missing_and_unsafe_approval(
    tmp_path, mutate, message
):
    records = _valid_records()
    mutate(records)
    path = tmp_path / "evidence.jsonl"
    _write(path, records)

    with pytest.raises(evidence.EvidenceError, match=message):
        evidence.reconcile(EXPECTED, path)
