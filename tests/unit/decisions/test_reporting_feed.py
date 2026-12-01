from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]


def test_reporting_feed_exposes_decision_evidence_without_applicant_features():
    sql = (ROOT / "services/loan-api/schema/011_decision_reporting_feed.sql").read_text()
    normalized = " ".join(sql.lower().split())

    assert "create or replace view decision_reporting_feed" in normalized
    for field in (
        "source_record_id", "source_event_id", "application_key", "recorded_at",
        "automated_decision", "recommendation", "final_disposition", "reason_codes",
        "model_name", "model_version", "feature_set_sha256", "shadow_model_version",
        "policy_version", "threshold", "score_orientation", "rollout_assignment",
        "shadow_score", "shadow_band", "shadow_threshold", "shadow_score_orientation",
        "reviewer", "final_reason_code", "evidence_status",
    ):
        assert field in normalized
    assert "l.automated_decision is true" in normalized
    assert "l.status in ('approved', 'rejected')" in normalized
    assert "when l.event_id is null and l.metadata is null then 'missing'" in normalized
    assert "feature vector" in normalized
    assert "citizen_id" not in normalized
    assert "full_name" not in normalized
