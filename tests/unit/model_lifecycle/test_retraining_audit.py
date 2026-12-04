from __future__ import annotations

import hashlib
import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "services" / "warehouse-orchestration" / "dags"))


def _load_dag_module():
    """Load DAG helpers without requiring the Airflow runtime in unit tests."""
    airflow = types.ModuleType("airflow")
    decorators = types.ModuleType("airflow.decorators")
    decorators.dag = lambda **_kwargs: lambda fn: (lambda: None)
    decorators.task = lambda fn: fn
    exceptions = types.ModuleType("airflow.exceptions")

    class AirflowFailException(Exception):
        pass

    class AirflowSkipException(Exception):
        pass

    exceptions.AirflowFailException = AirflowFailException
    exceptions.AirflowSkipException = AirflowSkipException
    operators = types.ModuleType("airflow.operators")
    python_operator = types.ModuleType("airflow.operators.python")
    python_operator.get_current_context = lambda: {}
    sys.modules.update({
        "airflow": airflow,
        "airflow.decorators": decorators,
        "airflow.exceptions": exceptions,
        "airflow.operators": operators,
        "airflow.operators.python": python_operator,
    })
    import evaluate_credit_retraining

    return evaluate_credit_retraining


dag_module = _load_dag_module()


def test_audit_event_identity_is_deterministic_for_same_action():
    first = dag_module._audit_event("candidate_submitted", "7", "a" * 64, {"run_id": "run-1"})
    second = dag_module._audit_event("candidate_submitted", "7", "a" * 64, {"run_id": "run-1"})
    assert first["event_id"] == second["event_id"]
    assert first["event_id"] == hashlib.sha256(json.dumps({
        "event_type": "candidate_submitted", "model_version": "7",
        "evidence_revision": "a" * 64, "details": {"run_id": "run-1"},
    }, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert first["occurred_at"]


def test_audit_write_fails_closed_without_ops_db_credentials(monkeypatch):
    for name in ("OPS_DB_HOST", "OPS_DB_USER", "OPS_DB_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("OPS_DB_NAME", raising=False)
    event = dag_module._audit_event("drift_evidence_accepted", "7", "b" * 64, {})
    with pytest.raises(Exception, match="audit configuration missing"):
        dag_module._record_retraining_audit(event)


def test_audit_write_uses_parameterized_idempotent_insert(monkeypatch):
    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, query, params):
            self.query, self.params = query, params
            seen["query"], seen["params"] = query, params

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def cursor(self):
            return Cursor()

    class Psycopg:
        @staticmethod
        def connect(**kwargs):
            seen["connect"] = kwargs
            return Connection()

    seen = {}
    monkeypatch.setitem(sys.modules, "psycopg2", Psycopg)
    for name, value in {"OPS_DB_HOST": "ops-db", "OPS_DB_USER": "writer", "OPS_DB_PASSWORD": "test"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("OPS_DB_NAME", raising=False)
    monkeypatch.setenv("OPS_DB_SSLMODE", "require")
    event = dag_module._audit_event("candidate_submitted", "7", "c" * 64, {"run_id": "r1"})

    dag_module._record_retraining_audit(event)

    assert seen["connect"]["host"] == "ops-db"
    assert seen["connect"]["dbname"] == "operations"
    assert seen["connect"]["sslmode"] == "require"
    assert "ON CONFLICT (event_id) DO NOTHING" in seen["query"]
    assert "run_id" not in seen["query"]
    assert seen["params"][0] == event["event_id"]
    assert json.loads(seen["params"][5]) == {"run_id": "r1"}
