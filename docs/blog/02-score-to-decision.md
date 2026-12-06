# Architecture, lab scope and decision flow

The platform takes a loan application through feature generation, scoring and review, then records the decision for reporting. It uses Home Credit data for development and synthetic applications for lab tests. The lab runs on Minikube and emulates selected AWS APIs. Production AWS capacity and realized portfolio impact remain open.

## Trace the event that closes the loop

In this project, the portal submits to the Loan API, which commits the application to PostgreSQL. Debezium and Kafka carry the change to Flink, which computes features for the online serving path. After readiness, the scoring service reads from Feast, invokes Triton and applies the decision policy. A decision recorder persists the recommendation. When policy routes an application to staff, the final disposition can arrive later.

A score-server health check answers whether inference can respond. An end-to-end check answers whether one submission produced one readiness event and one recorded automated decision. Those checks help locate different failures. For example, when Triton is healthy and decisions have stopped arriving, inspect feature readiness and the recorder before changing model infrastructure.

The post-reboot lab smoke checked 31 API assertions and six pipeline checks with a fresh synthetic user. It observed one recorded automated decision and no new enrichment dead letters. That run is evidence for the tested submission path. Use load tests to measure throughput and an explicit observation window to measure availability.

[Runtime sequences](../architecture/c4/docs/04-runtime-sequences.md) · [Lab evidence](../03-handoff/current-state.md) · [Guided lab](../learn/first-lab.md)

## Count the right outcomes

Airflow and dbt publish reporting views downstream of the transaction. When a dashboard is stale, the first question is whether the publication ran and how recent its source data is. A successful application API response alone gives no timing guarantee for the reporting mart.

A shadow model gives another decision against the same application. Pairing shadow and champion results tells you how many cases would move across the cutoff. Booked and repayment histories tell you what happened to accounts the active policy funded. Applications the active policy declined can lack outcomes, so a shadow swap-in count by itself cannot establish realized losses or profit.

A portfolio brief should report paired-score coverage for swap estimates, observed booking cohorts for outcome metrics, and equal time on book for vintage comparisons. These measures let a reviewer separate tested behavior from the questions that still require data.

[BI recovery](../03-handoff/lab-bi-recovery.md) · [Business outcomes](../01-business/business-outcomes.md) · [Release evidence](../03-handoff/current-state.md)


## Verification ledger

| Verified in the lab | Open or illustrative |
| --- | --- |
| One synthetic submission produced one readiness event and one recorded automated decision in the post-reboot smoke. | Production throughput, recovery and AWS target acceptance. |
| Both routed versions scored one live Feast profile with 9/23 inputs populated. Separately, each scored 25 golden rows in Triton. | Full-coverage online parity and a common independent holdout for model quality and fairness. |
| Both reporting sources answered queries. Synthetic cohorts demonstrate BI measures and layouts. | Panel-by-panel acceptance and realized booking, delinquency or loss impact. |
| The challenger ran in shadow. Its stored AUC was 0.68547, below the 0.72 promotion floor. | Shadow swaps estimate decision changes. Outcomes for applicants declined by the active policy can be unobserved. |

[Detailed evidence and release gates](../03-handoff/current-state.md) · [Next: Streaming features](03-streaming-features.md)
