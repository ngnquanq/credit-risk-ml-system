# A score is only one step in a credit decision

A model server can return a probability while an applicant is still waiting for a decision. The difference matters when you measure reliability, investigate an incident, or pitch a challenger model to a risk committee.

## Trace the event that closes the loop

In this project, the portal submits to the Loan API, which commits the application to PostgreSQL. Debezium and Kafka carry the change to Flink, which computes features for the online serving path. After readiness, the scoring service reads from Feast, invokes Triton and applies the decision policy. A decision recorder persists the recommendation. When policy routes an application to staff, the final disposition can arrive later.

A score-server health check answers whether inference can respond. An end-to-end check answers whether one submission produced one readiness event and one recorded automated decision. Those checks help locate different failures. For example, when Triton is healthy and decisions have stopped arriving, inspect feature readiness and the recorder before changing model infrastructure.

The post-reboot lab smoke checked 31 API assertions and six pipeline checks with a fresh synthetic user. It observed one recorded automated decision and no new enrichment dead letters. That run is evidence for the tested submission path. Throughput and availability require tests with their own workloads and observation windows.

[Runtime sequences](../architecture/c4/docs/04-runtime-sequences.md) · [Lab evidence](../03-handoff/current-state.md) · [Guided lab](../learn/first-lab.md)

## Count the right outcomes

Airflow and dbt publish reporting views downstream of the transaction. When a dashboard is stale, the first question is whether the publication ran and how recent its source data is. A successful application API response alone gives no timing guarantee for the reporting mart.

A shadow model gives another decision against the same application. Pairing shadow and champion results tells you how many cases would move across the cutoff. Booked and repayment histories tell you what happened to accounts the active policy funded. Applications the active policy declined can lack outcomes, so a shadow swap-in count by itself cannot establish realized losses or profit.

A portfolio brief should report paired-score coverage for swap estimates, observed booking cohorts for outcome metrics, and equal time on book for vintage comparisons. These measures let a reviewer separate tested behavior from the questions that still require data.

[BI recovery](../03-handoff/lab-bi-recovery.md) · [Business outcomes](../01-business/business-outcomes.md) · [Release evidence](../03-handoff/current-state.md)
