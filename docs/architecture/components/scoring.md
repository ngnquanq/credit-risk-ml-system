# Scoring and decision recording

## Knative event delivery

KafkaSource delivers readiness events into the scoring sequence. The API returns a CloudEvent and KafkaSink publishes the outcome. Exhausted delivery failures have a separate dead-letter path. Delivery issues can delay a case even when inference is healthy.

[Source or evidence](../../../services/scoring/deploy)

## Scoring service

The service resolves the active model bundle, reads Feast inputs and preprocesses them in feature order. The engine checks coverage and applies policy to the champion score. Challenger results go into shadow evidence. Challenger errors leave the champion decision intact.

[Source or evidence](../../../services/scoring/engine.py)

## Triton

Triton executes inference for the requested model version. The scoring service owns the decision band and explanation mapping. An inference failure can trigger referral even while intake remains available.

[Source or evidence](../../../services/scoring/triton.py)

## Decision recorder

The recorder consumes scores, readiness timeouts and scoring dead letters. It writes the status before committing the Kafka offset. Database errors leave messages eligible for replay. A database constraint protects one automated decision per application. Review and audit then use the persisted case history.

[Source or evidence](../../../services/loan-api/src/entrypoints/decision_recorder.py)

## Contract and commit boundaries

The registry validates the serving bundle before using it. The event carries the model version and feature-set digest when available. A late score can attach evidence to a case already in review. The recorder distinguishes this from writing a new automated disposition. [Bundle validation](../../../services/scoring/bundles.py) · [Recorder rules](../../../services/loan-api/src/decisions/recorder.py)

## Trace a ready event through prediction and persistence

1. [KafkaSource](../../../services/scoring/deploy/kafka-source.yaml) delivers into the [Knative sequence](../../../services/scoring/deploy/scoring-sequence.yaml). Read the sequence and sink manifests together to distinguish the reply and exhausted-delivery paths.
2. [app.py](../../../services/scoring/app.py) accepts the event in `score_by_id` and builds the CloudEvent reply. [engine.py](../../../services/scoring/engine.py) follows `decide_by_id` into feature retrieval, `decide`, and `_score_version`. The scoring pod is where feature compatibility and decision policy meet the prediction.
3. The [service manifest](../../../services/scoring/deploy/scoring-service.yaml) wires the Triton endpoint and timeouts, Feast registry and Redis, object-store access and the read-only routing mount. [registry.py](../../../services/scoring/registry.py) resolves bundles. Incorrect routing or bundle access can make a version unavailable despite a healthy Triton process.
4. The [recorder deployment](../../../services/loan-api/deploy/decision-recorder/09-decision-recorder.yaml) wires Kafka and database configuration. Follow event dispatch in the recorder entry point into `handle_decision`, `handle_timeout` or `handle_dead_letter`. If the database write raises, the offset remains uncommitted and the consumer can replay after recovery.

[Component guide](README.md)
