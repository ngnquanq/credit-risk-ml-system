{{
  config(
    materialized='table',
    engine='MergeTree()',
    order_by='(decision_date, model_version, challenger_version, champion_decision, challenger_decision)',
    description='Champion against challenger on the same applications (shadow): the swap-set table; aggregate only'
  )
}}

{#
  Siddiqi ch. 10 pp. 217-221, ch. 12 p. 301: compare two models by the 2x2 of their decisions on the same applicants.
  swap_in = the challenger would approve what the champion declines; swap_out = the reverse. Only automated decisions
  the champion actually scored and the challenger scored without error count; thin-file and unavailable referrals have
  no champion score (ADR-0024) and are left out. Shadow results are hypothetical: the champion decided every case,
  so outcomes of swap-ins are never observed (censored).
#}
WITH paired AS (
    SELECT
        decision_date,
        model_version,
        ifNull(shadow_model_version, '') AS challenger_version,
        multiIf(recommendation = 'approved', 'approve', recommendation = 'rejected', 'reject', 'review') AS champion_decision,
        multiIf(shadow_band = 'APPROVE', 'approve', shadow_band = 'REJECT', 'reject', 'review') AS challenger_decision,
        score,
        shadow_score
    FROM ({{ canonical_decisions() }})
    WHERE record_kind = 'automated'
      AND score IS NOT NULL
      AND shadow_score IS NOT NULL
      AND ifNull(shadow_error, '') = ''
      AND ifNull(shadow_model_version, '') != ''
)
SELECT
    decision_date,
    model_version,
    challenger_version,
    champion_decision,
    challenger_decision,
    multiIf(
        champion_decision = challenger_decision, 'agree',
        challenger_decision = 'approve' AND champion_decision != 'approve', 'swap_in',
        champion_decision = 'approve' AND challenger_decision != 'approve', 'swap_out',
        'other_disagreement'
    ) AS swap_class,
    count() AS applications,
    sum(toFloat64(score)) AS champion_score_sum,
    sum(toFloat64(shadow_score)) AS challenger_score_sum
FROM paired
GROUP BY decision_date, model_version, challenger_version, champion_decision, challenger_decision
