-- Stable, reporting-safe projection over the existing authoritative decision records.
-- One row represents one automated recommendation or one final human disposition. The internal
-- application key is retained for source reconciliation; applicant identifiers and feature vectors
-- are deliberately excluded. Legacy rows remain visible with evidence_status = 'missing'.
CREATE OR REPLACE VIEW decision_reporting_feed AS
SELECT
    l.id AS source_record_id,
    COALESCE(l.event_id, 'legacy:' || l.id::text) AS source_event_id,
    l.sk_id_curr AS application_key,
    l.created_at AS recorded_at,
    l.created_by AS recorded_by,
    l.automated_decision,
    CASE
        WHEN l.automated_decision IS TRUE THEN 'automated'
        WHEN l.status IN ('approved', 'rejected') THEN 'final_disposition'
        ELSE 'other'
    END AS record_kind,
    CASE WHEN l.automated_decision IS TRUE THEN l.status END AS recommendation,
    CASE WHEN l.automated_decision IS NOT TRUE AND l.status IN ('approved', 'rejected') THEN l.status END
        AS final_disposition,
    m->>'band' AS band,
    COALESCE(m->>'score', m->>'probability') AS score,
    m->'reason_codes' AS reason_codes,
    m->'reasons' AS reasons,
    m->>'model' AS model_name,
    m->>'model_version' AS model_version,
    m->>'feature_set_sha256' AS feature_set_sha256,
    m->>'policy_version' AS policy_version,
    m->>'threshold' AS threshold,
    m->>'score_orientation' AS score_orientation,
    m->>'rollout_assignment' AS rollout_assignment,
    m->>'decided_at' AS model_decided_at,
    m->'shadow'->>'version' AS shadow_model_version,
    m->'shadow'->>'probability' AS shadow_score,
    m->'shadow'->>'band' AS shadow_band,
    m->'shadow'->>'threshold' AS shadow_threshold,
    m->'shadow'->>'score_orientation' AS shadow_score_orientation,
    m->'shadow'->'reason_codes' AS shadow_reason_codes,
    m->'shadow'->>'error' AS shadow_error,
    m->>'reviewer' AS reviewer,
    m->>'reason_code' AS final_reason_code,
    CASE
        WHEN l.event_id IS NULL AND l.metadata IS NULL THEN 'missing'
        WHEN m ? 'model_version' OR m ? 'reason_codes' OR m ? 'reasons' THEN 'available'
        ELSE 'partial'
    END AS evidence_status
FROM application_status_log AS l
CROSS JOIN LATERAL (SELECT COALESCE(l.metadata, '{}'::jsonb) AS m) AS evidence
WHERE l.automated_decision IS TRUE
   OR (l.status IN ('approved', 'rejected') AND l.created_by <> 'decision-recorder');

COMMENT ON VIEW decision_reporting_feed IS
    'Reporting-safe source feed over automated recommendations and final human dispositions; raw features and applicant identifiers excluded.';
