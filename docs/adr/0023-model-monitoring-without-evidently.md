# ADR-0023: Model monitoring stays domain logic; no Evidently

## Status

Proposed. Awaiting the project owner's approval.

## Date

2026-11-28

## Deciders

Project owner (solution architect, data/ML architect).

## Serves

- **Outcomes:** [O2 Every application ends in a clear decision](../01-business/business-outcomes.md#o2-every-application-ends-in-a-clear-decision), a model whose behaviour is watched after release
- **Epics:** [E6 Fair, governed credit model](../02-product/epics.md#e6-fair-governed-credit-model), [E7 Automated, traceable model promotion](../02-product/epics.md#e7-automated-traceable-model-promotion)
- **Quality attributes:** operability, simplicity, auditability

## Context

Model monitoring is built: a daily CronJob in `services/model-lifecycle/monitoring/` (see [model serving, Monitoring](../architecture/model-serving.md#monitoring)).

- `events.py` reads decision events from `hc.scoring` for a window (or a JSONL file), drops duplicates by event id.
- `report.py` compares the champion's probabilities with `score_bins` (score PSI), the raw model inputs with `feature_bins` (CSI per input, plus the missing rate), shadow against champion probabilities, and reports approval, reject, manual review and unavailable rates. Status is `stable`, `investigate` or `shift` at 0.10 and 0.25, and `insufficient_data` below 100 events.
- `inputs.py` reads raw inputs from ClickHouse `application_mart` with a read-only user. `bundles.py` reads the bins that training stored with the model bundle.
- `prometheus.py` renders `model_monitoring_*` text for a file or a Pushgateway. A shift is a finding, the job exits 0.

The question raised: adopt Evidently (or a similar monitoring product) as a platform component.

What the platform already runs for this is Prometheus, Grafana and Alertmanager (kube-prometheus-stack). What it does not have: input data quality checks, an override report, Alertmanager rules for the model metrics, a periodic risk report, and early delinquency, because there are no loan outcomes yet.

## Decision

We will not add Evidently or any other monitoring product now.

1. **Drift and stability monitoring stays domain logic** in `services/model-lifecycle/monitoring/`: PSI on the score against `score_bins`, CSI per input against `feature_bins`, and the approval and manual-review rates. The bins come from the same bundle that serves the model, so monitoring and serving cannot disagree about the baseline.
2. **The platform provides only generic services**: Prometheus (scrape and store), Grafana (dashboards) and Alertmanager (routing). They stay domain-neutral. They hold no credit-risk definitions.
3. **Revisit** when a need appears that the domain code does not cover and building it costs more than adopting a tool (for example many models, or automated data-quality profiling across tables).

Gaps accepted for now, each a follow-up:

| Follow-up | Why it matters |
|---|---|
| Data quality checks on inputs (ranges, types, new categories) | The missing rate exists; a broken upstream value shows only indirectly as CSI |
| Override report, low-side and high-side | Needs reviewer decisions against the score; the review flow now exists ([E5](../03-handoff/E5-decision-delivery.md)) |
| Alertmanager rules on `model_monitoring_status` and PSI | Metrics exist; the dead-letter rules in `platform/foundation/observability/monitoring/rules/` are the pattern |
| Periodic risk report for the credit risk owner | The JSON report is the input |
| Early delinquency (first payment default) and vintage analysis | Need loan outcomes, which the system does not have yet |

## Alternatives Considered

| Option | Pros | Cons |
|--------|------|------|
| Domain monitoring job, generic platform (chosen) | The baseline comes from the model bundle; no new service; thresholds are the ones credit scoring practice uses; testable with the existing code | We maintain the PSI and CSI code and every gap above |
| Add Evidently (library or service) | Many drift tests and reports out of the box | A second definition of drift and its own baseline next to the bundle's bins; a new component to run and secure; most tests are not used by a scorecard-style review |
| Hosted ML observability product | Dashboards and alerting without work | Applicant-derived data leaves the cluster; cost; the lab has no outbound budget |

## Consequences

### Positive

- One definition of the baseline and of the stability thresholds, in code reviewed with the model.
- No new component to deploy, patch or scan.
- The platform stays reusable: another domain can use Prometheus and Grafana without credit-risk logic inside them.

### Negative

- Reports and alerts the product would give us must be written by us.
- The CSI input values come from the current mart row, not the value at decision time, so a restated value looks like drift (documented limit).

### Risks

- Monitoring that nobody reads. Mitigation: the Alertmanager rules follow-up.
- Without outcome data the job cannot say the model is wrong, only that its inputs or scores moved.

## Compliance

- `tests/unit/model_lifecycle/` monitoring tests (report, events, prometheus) keep the definitions stable.
- Dependencies between services follow [ADR-0015](0015-services-layout-high-cohesion-low-coupling.md) (import-linter); adding Evidently would also need an entry in the dependency and image scans.

## Notes

**From sources reviewed through NotebookLM** (wording and pages as supplied; not re-checked in the PDFs):

- Strengholt, *Data Management at Scale* 2nd ed., ch. 2, pp. 53 and 55: domain logic stays in its domain; shared services are domain-neutral.
- Wilson, ch. 14, pp. 422 and 433: keep the design simple; do not adopt tooling because others do.
- Siddiqi, *Intelligent Credit Scoring* 2nd ed., ch. 12 and 14: PSI and CSI for stability, override reports (low-side and high-side), vintage analysis. Manual review is for marginal credit risk.

**Inference, not from a source:** that a scorecard-style review does not need most Evidently tests; the cost comparison against building the follow-ups; the choice to revisit on multiple models or automated data profiling.
