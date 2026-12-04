"""Decision recorder (E5, E15): one status row per event, one automated decision per application.

Pure of Kafka: ``entrypoints/decision_recorder.py`` owns the consumer loop and
commits offsets only after ``handle*`` returns.
"""

from __future__ import annotations

from typing import Callable, Optional

from loguru import logger

from core.metrics import DECISIONS_TOTAL, SUBMIT_TO_DECISION

from . import fallback
from .status_log import RecordResult, StatusLogWriter, StatusRow

CREATED_BY = "decision-recorder"
SCORE_ATTACHED = "score_attached"
_KNOWN_DECISION_REASONS = frozenset({
    "score_band",
    "thin_file",
    "features_incomplete",
    "model_unavailable",
    "scoring_unavailable",
    "policy_referral",
})
# Fields copied from the scoring event into the status row's metadata.
_DECISION_METADATA = (
    "band", "score", "reasons", "reason_codes", "bands", "model", "model_version",
    "feature_set_sha256", "decided_at", "shadow", "policy_version", "threshold",
    "score_orientation", "rollout_assignment",
    # File rules (ADR-0024): codes and counts only.
    "feature_coverage", "feature_coverage_all", "missing_groups", "bureau_segment", "bureau_trades",
    # Decision-time development bin per model input, for characteristic stability (CSI); bin codes only, no values.
    "feature_bin_codes",
)

AuditHook = Callable[[str, str, dict], None]  # (action, sk_id_curr, details)


class DecisionRecorder:
    def __init__(self, writer: StatusLogWriter, audit: Optional[AuditHook] = None):
        self._writer = writer
        self._audit = audit
        self.already_decided_count = 0  # decisions dropped because the application already has one

    def handle_decision(self, event: dict) -> RecordResult:
        status = event.get("status")
        if status not in {"approved", "rejected", "manual_review"}:
            raise ValueError(f"Decision event {event.get('event_id')} has invalid status {status!r}")
        metadata = {k: event[k] for k in _DECISION_METADATA if k in event}
        sk_id_curr = str(event["sk_id_curr"])
        result = self._record(event["event_id"], sk_id_curr, status, metadata, "decision")
        if result is RecordResult.ALREADY_DECIDED:
            return self._attach_if_in_review(event["event_id"], sk_id_curr, status, metadata)
        return result

    def _attach_if_in_review(self, event_id: str, sk_id_curr: str, score_status: str, metadata: dict) -> RecordResult:
        """A model score never overrides manual review: keep it for the reviewer in a non-automated row."""
        if self._writer.automated_status(sk_id_curr) != "manual_review":
            return RecordResult.ALREADY_DECIDED
        # Attach only while the application is still in review. Once a person approved or rejected it, a late score
        # would add a manual_review row and put the application back in the queue: drop it (and count it) instead.
        if self._writer.latest_disposition(sk_id_curr) != "manual_review":
            return RecordResult.ALREADY_DECIDED
        # score and model fields stay at the top level because the review queue reads the latest row's metadata
        attached = {**metadata, "reasons": [SCORE_ATTACHED], "late_score": {**metadata, "status": score_status}}
        row = StatusRow(event_id=event_id, sk_id_curr=sk_id_curr, status="manual_review", created_by=CREATED_BY,
                        metadata=attached, automated_decision=False)
        result = self._writer.insert_once(row)
        if result is RecordResult.INSERTED:
            self.already_decided_count -= 1  # kept for the reviewer, not dropped
            logger.info(f"decision_score_attached_total sk_id_curr={sk_id_curr} event_id={event_id} proposed={score_status}")
            return RecordResult.SCORE_ATTACHED
        return result

    def handle_timeout(self, event: dict) -> RecordResult:
        decision = fallback.for_timeout(event.get("missing_groups", ()))
        # The readiness coordinator publishes {sk_id_curr, missing_groups, first_seen_ts} without an event id.
        event_id = event.get("event_id") or f"timeout:{event['sk_id_curr']}"
        return self._fallback({**event, "event_id": event_id}, decision)

    def handle_dead_letter(self, event: dict, event_id: str) -> RecordResult:
        decision = fallback.for_dead_letter(event.get("error"))
        return self._fallback({**event, "event_id": event_id}, decision)

    def _fallback(self, event: dict, decision: fallback.FallbackDecision) -> RecordResult:
        metadata = {"reasons": [decision.reason], **decision.detail}
        return self._record(
            event["event_id"], str(event["sk_id_curr"]), decision.status, metadata, "decision_fallback"
        )

    def _record(self, event_id: str, sk_id_curr: str, status: str, metadata: dict, action: str) -> RecordResult:
        # Audit first: a retry after a crash reproduces both, and the status insert is idempotent.
        if self._audit is not None:
            self._audit(action, sk_id_curr, {"status": status, "event_id": event_id, **metadata})
        row = StatusRow(event_id=event_id, sk_id_curr=sk_id_curr, status=status, created_by=CREATED_BY, metadata=metadata)
        result = self._writer.insert_once(row)
        if result is RecordResult.ALREADY_DECIDED:
            self.already_decided_count += 1
        elif result is RecordResult.INSERTED:
            self._observe_decision_metric(status, metadata)
            self._observe_submit_to_decision(sk_id_curr)
        self._log(result, event_id, sk_id_curr, status, metadata, action)
        return result

    @staticmethod
    def _observe_decision_metric(status: str, metadata: dict) -> None:
        try:
            reasons = metadata.get("reasons") or []
            raw = str(reasons[0]).strip() if reasons else ""
            reason = raw if raw in _KNOWN_DECISION_REASONS else ("none" if not raw else "other")
            DECISIONS_TOTAL.labels(status=status, reason=reason).inc()
        except Exception as exc:
            logger.warning(f"crs_decisions_total not observed: {type(exc).__name__}")

    def _observe_submit_to_decision(self, sk_id_curr: str) -> None:
        """crs_submit_to_decision_seconds: decision time minus submission time, for the SLO. Never blocks a decision."""
        try:
            seconds = self._writer.seconds_since_submission(sk_id_curr)
            if seconds is not None and seconds >= 0:
                SUBMIT_TO_DECISION.observe(seconds)
        except Exception as exc:  # a metric must not fail or delay recording a decision
            logger.warning(f"submit_to_decision not observed: {type(exc).__name__}")

    @staticmethod
    def _log(result: RecordResult, event_id: str, sk_id_curr: str, status: str, metadata: dict, action: str) -> None:
        who = {"id": CREATED_BY, "type": "service"}
        what = {"type": "application", "id": sk_id_curr}
        common = dict(actor=who, target=what, action="record_decision", sk_id_curr=sk_id_curr,
                      model_version=metadata.get("model_version"), event_id=event_id, outcome=status, result=result.value)
        common = {k: v for k, v in common.items() if v is not None}
        if result is RecordResult.ALREADY_DECIDED:
            # Not an audit event (nothing was recorded); a plain warning that operations can count.
            logger.warning(f"decision_already_decided_total sk_id_curr={sk_id_curr} event_id={event_id} outcome={status}")
        elif action == "decision":
            logger.info("Decision recorded", event="decisions.recorded", status="SUCCESS", **common)
        else:
            reasons = metadata.get("reasons") or ["unknown"]
            logger.warning("Fallback decision recorded", event="decisions.fallback.applied", status="SUCCESS",
                           reason_code=str(reasons[0])[:60], **common)
