# CDC, streaming and feature readiness

## Debezium and Kafka

Debezium reads committed PostgreSQL changes and publishes them to Kafka. Independent consumer groups can catch up at different rates. Connector or broker lag delays feature production after the API has accepted a case.

[Source or evidence](../../../contracts/topics/topics.env)

## Flink and enrichment workers

The application job derives inputs from CDC. The bureau worker fetches external history for the bureau aggregation job. The warehouse worker looks up internal history. These are three independent feature paths. Failed enrichment can leave an incomplete application until recovery or hard timeout.

[Source or evidence](../../../services/stream-features/flink/jobs)

## Feast materializer

The stream processor consumes feature groups and writes online values to Redis. Feast definitions establish how the scoring reader resolves those values. A producer schema change can affect readiness or leave scoring with missing inputs.

[Source or evidence](../../../services/feature-store/feast_repo/stream_processor.py)

## Readiness coordinator

Redis Lua operations track arrivals and claim either ready or timeout. A soft timeout warns. The hard deadline claims a timeout for an incomplete case. Publish and confirmation are separate. The sweeper can replay an unconfirmed claim after a crash, so downstream handling must tolerate repeats.

[Source or evidence](../../../services/feature-store/feast_repo/readiness.py)

## Crash boundaries

The coordinator uses dispatching and timing-out claims before the terminal dispatched and timed-out markers. The sweeper can retry publication if confirmation never happens. Redis readiness TTLs must cover the hard deadline and redispatch window. A replayed ready event can reach scoring again, so distinguish event delivery from persistence guarantees. [Claim script](../../../services/feature-store/feast_repo/readiness_arrive.lua) · [Sweep script](../../../services/feature-store/feast_repo/readiness_sweep.lua)

## Trace CDC to scoring readiness

1. [Connector bootstrap](../../../services/stream-features/bootstrap/create-connectors.sh) configures the CDC connector. Match its output to [shared topic configuration](../../../contracts/topics/topics.env). PostgreSQL is the transaction boundary. Kafka lets consumers advance independently after commit.
2. Follow the [Flink jobs](../../../services/stream-features/flink/jobs) and both [enrichment worker entry points](../../../services/loan-api/src/entrypoints). Keep application, bureau and warehouse-derived features distinct when tracing offsets and diagnosing lag.
3. In [stream_processor.py](../../../services/feature-store/feast_repo/stream_processor.py), trace `run_consumer_thread`, `process_kafka_batch` and `_flush_batch_to_redis`. Then read the ready and timeout publication functions and their delivery confirmation callbacks.
4. [Feast configuration](../../../services/feature-store/deploy/feast-configmap.yaml) declares a 30-second soft warning, a 900-second hard timeout, a 15-second sweep interval, a 60-second redispatch threshold and a 24-hour readiness key TTL. These are manifest values. Check target overlays before attributing them to a running deployment.

The soft threshold surfaces lag while work can still complete. The hard threshold bounds the wait before manual review. Redis retains the claim long enough for the sweeper to recover an unconfirmed publication. Lowering the hard timeout can increase referrals during ordinary enrichment lag. Increasing it can delay review for genuinely incomplete cases.

[Component guide](README.md)
