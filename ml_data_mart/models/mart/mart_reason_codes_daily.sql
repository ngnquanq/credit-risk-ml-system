{{
  config(
    materialized='table',
    engine='MergeTree()',
    order_by='(decision_date, model_version, outcome, reason_code)',
    description='Daily reason-code frequency per automated outcome. Codes only, no free text; a decision can carry several codes'
  )
}}

WITH decisions AS (
    SELECT decision_date, model_version, recommendation AS outcome, source_event_id, reason_codes
    FROM ({{ canonical_decisions() }})
    WHERE record_kind = 'automated' AND recommendation != ''
),
outcomes AS (
    SELECT decision_date, model_version, outcome, count() AS decisions_in_outcome
    FROM decisions
    GROUP BY decision_date, model_version, outcome
),
coded AS (
    SELECT decision_date, model_version, outcome, reason_code, uniqExact(source_event_id) AS decisions_with_reason
    FROM decisions
    ARRAY JOIN reason_codes AS reason_code
    WHERE reason_code != ''
    GROUP BY decision_date, model_version, outcome, reason_code
)
SELECT
    c.decision_date AS decision_date,
    c.model_version AS model_version,
    c.outcome AS outcome,
    c.reason_code AS reason_code,
    c.decisions_with_reason AS decisions_with_reason,
    o.decisions_in_outcome AS decisions_in_outcome
FROM coded AS c
INNER JOIN outcomes AS o
    ON c.decision_date = o.decision_date AND c.model_version = o.model_version AND c.outcome = o.outcome
