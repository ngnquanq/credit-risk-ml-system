{{
  config(
    materialized='table',
    engine='MergeTree()',
    order_by='(decision_date, model_version, recommendation, final_disposition)',
    description='Daily matrix of automated recommendation against final disposition with override direction; aggregate only'
  )
}}

WITH paired AS (
    {{ automated_with_disposition() }}
),
counts AS (
    SELECT
        decision_date,
        model_version,
        recommendation,
        if(final_disposition = '', 'pending', final_disposition) AS final_disposition,
        override_direction,
        count() AS applications
    FROM paired
    GROUP BY decision_date, model_version, recommendation, final_disposition, override_direction
),
top_reasons AS (
    SELECT
        decision_date,
        model_version,
        recommendation,
        if(final_disposition = '', 'pending', final_disposition) AS final_disposition,
        override_direction,
        topK(1)(reason_code)[1] AS top_reason_code
    FROM paired
    ARRAY JOIN reason_codes AS reason_code
    GROUP BY decision_date, model_version, recommendation, final_disposition, override_direction
)
SELECT
    c.decision_date AS decision_date,
    c.model_version AS model_version,
    c.recommendation AS recommendation,
    c.final_disposition AS final_disposition,
    c.override_direction AS override_direction,
    c.applications AS applications,
    t.top_reason_code AS top_reason_code
FROM counts AS c
LEFT JOIN top_reasons AS t
    ON c.decision_date = t.decision_date
   AND c.model_version = t.model_version
   AND c.recommendation = t.recommendation
   AND c.final_disposition = t.final_disposition
   AND c.override_direction = t.override_direction
