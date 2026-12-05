# Why application changes flow through Kafka and Flink

An application should enter the decision pipeline when its database transaction commits. The Loan API owns the write to PostgreSQL. Debezium reads the change log and publishes through Kafka, giving the pipeline one source for application changes. This avoids having the request handler coordinate a database commit and a separate Kafka publish that could fail independently.

## Materialize features before scoring

Flink transforms application events and aggregates bureau data. The feature store makes those derived values available at scoring time. A readiness signal starts the scoring path once the required inputs are available under the configured rules. The decision recorder is a separate consumer and enforces one automated decision per application in the operational database. That constraint matters when messages are delivered again after a restart.

This design makes replay possible, but it puts operational responsibility on the CDC connector, topic contracts, Flink checkpoints and readiness state. When submissions succeed and decision counts stop increasing, check connector lag, streaming job health and readiness events before inspecting Triton. An intact broker alone gives little information about the state of the consumer path.

The lab smoke observed one readiness event and one automated decision for a fresh synthetic application. An earlier feature parity exercise compared 53 bureau features across dbt and Flink for 50 records. Those checks cover different boundaries: event delivery and transformation consistency.

[CDC architecture decision](../adr/0019-cdc-is-the-only-application-event-source.md) · [Flink jobs](../../services/stream-features/flink/jobs) · [Exactly-once readiness handoff](../03-handoff/E3-exactly-once-readiness.md) · [Flink recovery](../runbooks/flink-restore.md)
