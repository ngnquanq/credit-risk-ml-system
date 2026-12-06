# Training, promotion and drift

## Training inputs and registration

The pipeline trains on a snapshot with an ordered feature contract. Training registers artifacts, metrics and available lineage in MLflow. Missing lineage blocks some comparisons and reduces reproducibility.

[Source or evidence](../../../services/model-lifecycle/training)

## Validation and promotion

Validation assesses model quality and governance evidence. The promoter reconciles desired versions, prepares serving artifacts, checks Triton and updates routing after checks pass. A failed promotion leaves the current route active where recovery succeeds.

[Source or evidence](../../../services/model-lifecycle/promoter/reconcile.py)

## Monitoring

The monitoring job reads decision and feature evidence and publishes model reports. Score and feature drift have different denominators. Missing feature coverage can limit diagnosis even when score monitoring works.

[Source or evidence](../../../services/model-lifecycle/monitoring)

## Retraining gate

Airflow verifies drift, resolves the model feature contract and validates published labeled snapshots. It can submit a deduplicated Kubeflow candidate run. Insufficient eligible outcomes blocks that training path. Candidate registration and promotion are separate actions.

[Source or evidence](../../../services/warehouse-orchestration/dags/evaluate_credit_retraining.py)

## Routing and deduplication

Scoring reads the active routing configuration and loads versioned bundles. The retraining workflow uses a deterministic run name and a PostgreSQL advisory lock around the lookup and submission. The candidate alias is empty on this path. Separate these safeguards from independent holdout and fairness evidence. [Routing reader](../../../services/scoring/routing.py) · [Retraining checks](../../../services/warehouse-orchestration/retraining_logic.py) · [Promotion gate](../../../services/model-lifecycle/validation/gate.py)

## Trace an approved model and a drift signal

1. Start at the [Kubeflow pipeline](../../../services/model-lifecycle/pipeline/pipeline.py) and follow the training package into registration and [lineage](../../../services/model-lifecycle/training/lineage.py). The snapshot and feature manifest let a reviewer identify the data and inputs behind a version.
2. Trace `run_once` and `_reconcile` in the [promoter](../../../services/model-lifecycle/promoter/reconcile.py). The promoter separates desired registry state from active serving state. It checks evidence, stages bundles and Triton versions, then writes routing. An alias change alone gives no evidence that the scoring service loaded the model.
3. Trace `verify_alert_and_drift`, `resolve_model_contract`, `validate_published_snapshot`, `retraining_gate` and `start_candidate` in the [Airflow DAG](../../../services/warehouse-orchestration/dags/evaluate_credit_retraining.py). Evidence and snapshot checks precede candidate submission. The deterministic name and advisory lock protect against duplicate runs. Candidate registration leaves the promotion decision available for separate assessment.

[Component guide](README.md)
