"""Keep personal data out of audit details (E13 §4.2).

Each action has an allow-list of detail keys. Anything else (names, dates of birth,
phone numbers, document ids, free text that was not asked for) is dropped.
"""

from __future__ import annotations

import re

_COMMON = frozenset({"rule", "reason", "channel", "branch_id", "event_id", "status"})
_ALLOWED: dict[str, frozenset[str]] = {
    "submit_application": frozenset({"channel", "branch_id", "consent"}),
    "lookup_customer": frozenset({"purpose", "result_count", "same_branch"}),
    "decision": frozenset({"band", "score", "reasons", "reason_codes", "bands", "model", "model_version",
                           "feature_set_sha256", "decided_at"}),
    "decision_fallback": frozenset({"reasons", "missing_groups", "error"}),
    "review_decision": frozenset({"from_status", "to_status", "reason_code", "reason"}),
    "review_recorded": frozenset({"reason_code"}),
    "override_decision": frozenset({"direction", "reason_code", "from_status"}),
    "override_recorded": frozenset({"direction", "reason_code", "from_status"}),
    "claim_review": frozenset({"operation"}),
    "propose_policy_change": frozenset({"payload"}),
    "approve_policy_change": frozenset({"payload", "proposed_by"}),
    "add_case_note": frozenset({"note_length"}),
    "flag_concern": frozenset({"concern_type"}),
    "model_promoted": frozenset({"model", "model_version", "git_commit", "approved_by"}),
    # Key operations: ids, counts and digests of ciphertext only, never key material (see audit/key_events.py).
    "pii_rewrap": frozenset({"key_ids", "key_action", "counts"}),
    "hmac_key_version_change": frozenset({"key_ids", "key_action", "counts"}),
    "signing_key_rotation": frozenset({"key_ids", "key_action", "realm", "step"}),
    "key_backup": frozenset({"key_ids", "key_action", "ciphertext_sha256"}),
    "key_restore_drill": frozenset({"key_ids", "key_action", "ciphertext_sha256", "counts"}),
}
_MAX_TEXT = 500
# The log is append-only, so identifiers typed into free text could never be erased: mask emails and runs of 8 or more
# digits (citizen id, phone, account number, date of birth). Names are not detected; reason_code is the structured field.
_FREE_TEXT = frozenset({"reason", "error"})
_IDENTIFIER = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\+?\d(?:[ ./-]?\d){7,}")


def sanitize(action: str, details: dict | None) -> dict:
    allowed = _COMMON | _ALLOWED.get(action, frozenset())
    clean = {}
    for key, value in (details or {}).items():
        if key not in allowed:
            continue
        if isinstance(value, str) and key in _FREE_TEXT:
            value = _IDENTIFIER.sub("[redacted]", value)
        if isinstance(value, str) and len(value) > _MAX_TEXT:
            value = value[:_MAX_TEXT]
        clean[key] = value
    return clean
