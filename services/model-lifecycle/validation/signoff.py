"""Record one dual-key sign-off on a registered model version (ADR-0026).

    python -m validation.signoff --version 7 --stage model_validation --by <name> [--decision approved|rejected]

Writes the model version tags ``signoff.<stage>`` (``approved@<UTC time>``) and ``signoff.<stage>.by``. A stage that
already carries a sign-off is refused: a signature is never overwritten. The signer may not be the run's own author.
Each outcome is printed as one JSON audit event on stdout. The E13 hash-chained audit trail lives in the loan API
and is not reachable from the model registry, so this event is the record until a publisher is wired to it.
Environment: ``MLFLOW_TRACKING_URI``, ``MLFLOW_MODEL_NAME`` (default ``credit_risk_model``).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from typing import Callable, Optional

from validation.gate import AUTHOR_TAGS, DEV_STAGE, RISK_STAGE, VALIDATION_STAGE

STAGES = (DEV_STAGE, VALIDATION_STAGE, RISK_STAGE, "post_implementation_review")
DECISIONS = ("approved", "rejected")


class SignoffError(Exception):
    pass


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


def main(argv: Optional[list] = None, client=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m validation.signoff", description=__doc__.split("\n")[0])
    ap.add_argument("--version", required=True)
    ap.add_argument("--stage", required=True, choices=STAGES)
    ap.add_argument("--by", required=True, help="the signer's name or staff id")
    ap.add_argument("--decision", default="approved", choices=DECISIONS)
    ap.add_argument("--model", default=os.getenv("MLFLOW_MODEL_NAME", "credit_risk_model"))
    a = ap.parse_args(argv)
    if client is None:
        from mlflow import MlflowClient

        client = MlflowClient()
    try:
        event = record(client, a.model, a.version, a.stage, a.by, a.decision)
    except SignoffError as exc:
        print(json.dumps({"event": "model.signoff_refused", "model": a.model, "version": a.version,
                          "stage": a.stage, "by": a.by, "reason": str(exc)}))
        return 1
    print(json.dumps(event))
    return 0


if __name__ == "__main__":
    sys.exit(main())
