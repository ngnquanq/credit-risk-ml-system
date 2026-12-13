# Model serving

How a trained model reaches a live decision. Decision record: [ADR-0018](../adr/0018-serve-the-model-with-triton.md). The model is data in object storage, not an image. This page describes the design as of 2026-11-27. Paths are the agreed contract. Measured numbers are from the lab run of 2026-11-27 (RTX 3060 12 GB, 24-core host). Reconciled with the code on 2026-11-27.

## End to end

```mermaid
flowchart LR
    T[Training run] -->|serving/ bundle| M[(MLflow)]
    H[Reviewer tags validation.approved,<br/>then sets alias champion or challenger] --> M
    P[Promoter<br/>reconciles every 15 s] -->|reads aliases and bundle| M
    P -->|write once| B[(MinIO<br/>triton-models<br/>model-bundles)]
    P -->|config.pbtxt, explicit load| TR[Triton FIL]
    TR -->|reads versions| B
    P -->|parity gate passed| R[ConfigMap<br/>scoring-routing]
    R --> S[Scoring service<br/>Knative Service]
    S -->|gRPC, named version| TR
    S -->|hc.scoring with shadow| K[(Kafka)]
    K --> MON[Monitoring CronJob<br/>PSI, CSI, shadow]
    B -->|score_bins, feature_bins| MON
```

Parts:

| Part | Path | Role |
|---|---|---|
| Training export | `services/model-lifecycle/training/serving_export.py` | Writes the bundle and checks it against the sklearn pipeline |
| Shared preprocessing | `libs/preprocessing` | `fit`, `transform`, `params_digest`. Used by training and serving |
| Validation | `services/model-lifecycle/validation/` | Holdout metrics, `validation.json`, the champion gate, bins and PSI |
| Promoter | `services/model-lifecycle/promoter/` | Stateless reconciler. The only writer of the repository and the routing |
| Triton | `platform/ml/triton/` | One Deployment in `model-serving`, FIL backend, explicit model control |
| Scoring | `services/scoring/` | One Knative Service. Feast, `transform`, Triton, policy |
| Monitoring | `services/model-lifecycle/monitoring/` | Daily CronJob in `kserve`: PSI, CSI, shadow comparison, decision mix |
| Bundle storage | `platform/ml/model-serving/bundle-storage` | MinIO `serving-minio.model-serving:9000` |

## The serving bundle

Written by training into the run artifact folder `serving/`:

| File | Content |
|---|---|
| `xgboost.ubj` | Booster in universal binary JSON |
| `preprocess.json` | Frozen parameters for `preprocessing.transform` |
| `feature_order.json` | Model input columns in matrix order |
| `reason_map.json` | Feature to reason code, explainable features only |
| `feast_metadata.yaml` | The run's Feast contract |
| `golden.parquet` | Raw model inputs, expected matrix, expected probability and margin. No direct identifiers |
| `score_bins.json` | Equal-population bins (deciles) of P(default) on the holdout. The PSI baseline |
| `feature_bins.json` | Bins per raw model input on the training sample. The CSI baseline |
| `manifest.json` | sha256 of every file, `feature_set_sha256`, params digest, xgboost version, feature count, golden rows |

`reason_map.json` now ships in every bundle. This fixes the old bug where reason codes were empty.

The promoter copies `xgboost.ubj` to the Triton repository and every other file the manifest lists to `model-bundles`. `validation.json` is not in the bundle. It sits in the MLflow run under `validation/`, with the `val_*` metrics and the tags `validation.report_sha256`, `validation.oot_available` and `validation.status=pending_review`.

## Bucket layout

```
triton-models/                     Triton model repository
  credit_risk/
    config.pbtxt                   lists the live versions
    <mlflow_version>/xgboost.ubj
model-bundles/
  credit_risk/<mlflow_version>/
    preprocess.json  feature_order.json  reason_map.json
    feast_metadata.yaml  manifest.json  golden.parquet
    score_bins.json  feature_bins.json
```

Version folders are write-once. The promoter never overwrites one and never deletes. `make k8s-model-buckets` creates the buckets (also `feast-registry`), five MinIO users and the Secrets through `platform/ml/model-serving/provision-buckets.sh`. Keys come from environment variables and are never printed. Credentials are separate Secrets:

| Secret | Namespace | Access |
|---|---|---|
| `promoter-storage-writer` | `model-serving` | Read and write, these two buckets only |
| `triton-models-reader` | `model-serving` | Read-only |
| `model-bundles-reader` | `kserve` | Read-only. Used by scoring and the monitoring job |
| `feast-registry-reader` | `kserve` | Read-only on `feast-registry`. Used by scoring |
| `feast-registry-writer` | `feature-registry` | Read and write on `feast-registry` only. Used by the Feast apply job and stream |

## `config.pbtxt`

Written by the promoter. One file per model.

```
name: "credit_risk"
backend: "fil"
max_batch_size: 1024
default_model_filename: "xgboost.ubj"
input [{ name: "input__0" data_type: TYPE_FP32 dims: [ <n_features> ] }]
output [{ name: "output__0" data_type: TYPE_FP32 dims: [ 2 ] },
        { name: "treeshap_output" data_type: TYPE_FP32 dims: [ <n_features + 1> ] }]
version_policy: { specific: { versions: [6, 7, 8] } }
instance_group [{ count: 1 kind: KIND_GPU }]
parameters [{ key: "model_type" value: { string_value: "xgboost_ubj" } },
            { key: "output_class" value: { string_value: "true" } },
            { key: "predict_proba" value: { string_value: "true" } },
            { key: "threshold" value: { string_value: "0.5" } }]
dynamic_batching { max_queue_delay_microseconds: 200 }
```

`output__0[:, 1]` is the probability of default. `treeshap_output[:, :n]` is the SHAP value per feature in raw margin space, and the last column is the bias. The row sums to the raw margin. Scoring checks this additivity before it builds reason codes. Confirmed on the lab Triton 2.74.0 (FIL backend, 23 features): `input__0` is `[-1, 23]`, `output__0` is `[-1, 2]`, `treeshap_output` is `[-1, 24]`. The FIL backend refuses to load a model with `output_class` unless the `threshold` parameter exists, even when `predict_proba` is true, so the promoter writes `threshold` (unused).

The `versions` list is sorted by number, not by role. `instance_group` is `KIND_CPU` when the promoter runs with `TRITON_DEVICE=cpu`. The CPU variant of the Deployment is `platform/ml/triton/cpu`.

Triton starts with `--model-repository=s3://http://serving-minio.model-serving.svc.cluster.local:9000/triton-models --model-control-mode=explicit --load-model=credit_risk --strict-model-config=true --exit-on-error=false --strict-readiness=false`. The `s3://http://host:port/bucket` form works against MinIO (confirmed: Triton read the empty bucket at start and loaded version 1 later). The repository can be empty at first start, and the pod is Ready without a model so that the promoter can reach it and load one. Requests always name `model_version`. The default version is never used.

## `routing.json`

ConfigMap `scoring-routing` in namespace `kserve`, key `routing.json`. Only the promoter writes it after the parity gate passes. The scoring manifests create it empty so reapplying them preserves the promoter's routing. Until scoring loads a champion bundle, its readiness probe returns 503. The Sequence can retry and dead-letter events during this window. Wait for the first ready route before submitting applications. [Startup and delivery behavior](../runbooks/scoring-down.md#startup-and-delivery-failures)

Scoring polls the mounted `/etc/scoring/routing/routing.json` every 5 s. Allow for the promoter cycle (up to 15 s), model load and parity checks, then ConfigMap propagation by the kubelet. In the lab a switch reached one scoring pod about 35 s after the promoter write, and a rollback had yet to reach that pod 45 s after its write. Check the active version in the serving replicas.

```json
{
  "model": "credit_risk",
  "champion": "7",
  "challenger": "8",
  "previous": "6",
  "updated_at": "2026-11-27T09:30:00Z",
  "manifests": {"6": "<sha256>", "7": "<sha256>", "8": "<sha256>"},
  "champion_activated_at": "2026-11-27T09:30:00Z",
  "roles": {
    "champion": {"triton_model": "credit_risk", "bundle_uri": "s3://model-bundles/credit_risk/7"},
    "challenger": {"triton_model": "credit_risk_width_23", "bundle_uri": "s3://model-bundles/credit_risk_width_23/8"}
  }
}
```

`challenger` and `previous` may be `null`. `roles` pins the Triton model name and the bundle location of each routed version, so a champion and a challenger of different input widths can be served side by side. Scoring and monitoring resolve both from the route. A routing file without `roles` (written before this field existed) falls back to the single model name and the default bundle location. Scoring reloads its bundle cache when the ConfigMap changes.

## One promotion

```mermaid
sequenceDiagram
    autonumber
    actor H as Human
    participant ML as MLflow
    participant P as Promoter
    participant S3 as MinIO
    participant TR as Triton
    participant RC as scoring-routing
    H->>ML: tag version 7 validation.approved=true
    H->>ML: set alias champion = 7
    loop every 15 s
        P->>ML: read aliases, version tags, run metrics
        P->>P: compare with routing and bucket folders
    end
    P->>P: validation gate (tag, val_auc, calibration gap)
    P->>ML: download serving/ of version 7
    P->>P: verify sha256 against manifest.json
    P->>S3: write triton-models/credit_risk/7 and model-bundles/credit_risk/7 (once)
    P->>S3: write config.pbtxt with the new version list
    P->>TR: load model credit_risk (explicit)
    P->>P: run golden set through transform
    P->>TR: infer golden set, version 7
    alt matrix equal, probability within 1e-5, shap sum within 1e-3
        P->>RC: patch routing.json
        P-->>P: log model.promotion
    else gate, hash, load or parity failure
        P-->>P: log model.promotion_rejected with reason
        Note over RC: routing unchanged, retry after the 60 s cooldown
    end
```

Rules the code follows:

| Rule | Detail |
|---|---|
| Gate first | The validation gate runs before anything is stored or loaded, for a champion that is not yet routed |
| Parity only when new | A version already routed with the same manifest skips the parity gate |
| Challenger never blocks | A challenger that fails is skipped. A champion switch or rollback still goes ahead |
| One input width per Triton model name | Versions that share a Triton model name must share `n_features`; a different width is rejected as `n_features_changed`. A new feature set gets its own model name through `roles` |
| Write once | A run whose manifest differs from the stored one is rejected as `manifest_conflict` |
| Golden coverage | The parity gate only sees what the 1,000 golden rows exercise. In the lab run a bundle whose `preprocess.json` had a changed imputation value for `AMT_ANNUITY` (rarely missing) and consistent hashes passed with the same max difference as the original. A changed clip bound that the golden rows hit was rejected as `preprocessing_mismatch`. A changed `preprocess.json` with an unchanged `preprocess_params_sha256` is rejected earlier as `bundle_invalid` |
| Cooldown | A rejected target is not retried for 60 s (`COOLDOWN_SECONDS`) |
| No deletes | Routed versions stay loaded. Only versions no longer routed are unloaded, after routing is written |

Rejection reasons seen in `model.promotion_rejected`: `validation_failed`, `manifest_conflict`, `bundle_invalid`, `triton_unavailable`, `n_features_changed`, `preprocessing_mismatch`, `probability_mismatch`, `shap_mismatch`, `triton_infer_failed`, `unexpected_output`. After a restart the promoter reads the same state and continues, because nothing is kept in memory.

## Validation gate

Training computes holdout metrics on a sample the model never trained on and writes `validation.json` with AUC, Gini, KS, Brier, mean predicted against observed default rate, the calibration gap and equal-population calibration bins. Out-of-time metrics are `available: false` because the Home Credit training table has no application date, so no later period can be held out. Nothing is simulated.

A champion needs all of these:

| Rule | Default | Source of the number |
|---|---|---|
| Model version tag `validation.approved` is `true`, set by a human | required | Siddiqi: validation includes a qualitative review |
| `val_auc`, `val_mean_pred`, `val_observed_rate` exist | required | |
| `val_auc` at least | 0.70 | This project's starting value, not from a source |
| `abs(val_mean_pred - val_observed_rate)` at most | 0.02 | This project's starting value, not from a source |

Discrimination and calibration are checked separately because a model can rank well and still be badly calibrated (Siddiqi, via NotebookLM). The thresholds are configuration in `validation/gate.py` (`VALIDATION_MIN_AUC`, `VALIDATION_MAX_CALIBRATION_GAP`, `VALIDATION_REQUIRE_APPROVAL`). The promoter validates its configuration at startup. Explicit individual variables override JSON settings in `VALIDATION_THRESHOLDS`, which override the built-in defaults.

## One scoring request

```mermaid
sequenceDiagram
    autonumber
    participant K as Knative Sequence
    participant S as Scoring service
    participant F as Feast
    participant TR as Triton
    participant O as hc.scoring
    K->>S: feature_ready CloudEvent
    S->>F: get online features
    S->>S: load routing.json and bundle of champion (cached)
    S->>S: transform(params, frame)
    S->>TR: infer, version = champion
    alt Triton ok within 300 ms (SCORING_TRITON_TIMEOUT_MS)
        TR-->>S: probability, treeshap_output
        S->>S: policy, reason codes from reason_map
    else unavailable, timeout or bundle missing
        S->>S: decide_unavailable (manual review)
    end
    opt challenger set
        S->>TR: infer, version = challenger (own 300 ms deadline)
        TR-->>S: probability, treeshap_output (or error)
    end
    S->>O: decision event with shadow
```

The shadow call never changes the decision, and a shadow error is only recorded.

The decision is `decide_unavailable` (manual review, never approve) when:

| Cause | Meaning |
|---|---|
| `no_champion` | Routing has no champion yet |
| `bundle_unavailable` | The champion bundle failed to load or verify. Scoring retries after 30 s |
| `timeout` | Triton did not answer within 300 ms |
| `triton_error` | Any other Triton failure, including a version that is not loaded |
| `bad_response` | Triton answered with an unusable probability |
| `feature_data_unavailable` | No online feature values for the applicant |

Metrics at `/metrics`: `scoring_requests_total{outcome}`, `scoring_triton_latency_seconds{role}`, `scoring_triton_errors_total{role,cause}`, `scoring_feature_missing_total{feature}`, `scoring_unavailable_decisions_total{cause}`, `scoring_bundle_rejected_total{reason}`.

## Decision event, `shadow` field

`model_version` is the champion. `shadow` is absent when there is no challenger.

```json
{
  "model_version": "7",
  "probability": 0.18,
  "shadow": {"version": "8", "probability": 0.21, "band": "review",
             "reason_codes": ["R12"], "latency_ms": 9}
}
```

On failure: `"shadow": {"version": "8", "error": "timeout"}`. The `error` value is `bundle_unavailable`, `shadow_error`, or a Triton cause (`timeout`, `triton_error`, `bad_response`). The contract is in [E5](../03-handoff/E5-decision-delivery.md).

## Monitoring

`services/model-lifecycle/monitoring/` runs as a CronJob in `kserve` at 02:15 UTC every day (`make k8s-model-monitoring`). It reads decision events from `hc.scoring` for the last 24 hours (duplicates by event id dropped), the champion named in `routing.json`, and that version's `score_bins.json` and `feature_bins.json` from `model-bundles`.

On the Minikube lab, run `make k8s-monitoring` before `make k8s-model-monitoring`. The latter applies the internal Pushgateway, ServiceMonitor and Prometheus rules, then configures the CronJob to publish a single replacement group named `model_monitoring`. A gateway restart clears that group's live samples until the next successful job.

To validate the path, create a one-off Job from `cronjob/model-monitoring` in `kserve`, wait for it to complete, and query `push_time_seconds{job="model_monitoring"}` and `model_monitoring_events{job="model_monitoring"}` in Prometheus. `ModelMonitoringReportStale` detects missing or stale pushes and `ModelMonitoringDrift` checks the overall status of a fresh report. Check firing alerts in Alertmanager. The stock lab chart uses the null receiver, so external delivery requires a receiver configured for that environment.


| Output | Definition |
|---|---|
| Score PSI | Champion probabilities against `score_bins` |
| CSI per input | Raw values of the scored applicants against `feature_bins`, plus the missing rate. Raw values come from ClickHouse `application_mart` (`mart_application`, `mart_bureau_features`), read-only. Inputs that exist only in Feast are listed as unavailable |
| Shadow | PSI of shadow against champion probabilities, and the share of events where both chose the same band |
| Decision mix | Approval, reject, manual review and unavailable rates, mean probability |

Status: `stable` below 0.10, `investigate` from 0.10 to 0.25, `shift` above 0.25 (Siddiqi, via NotebookLM). `insufficient_data` when fewer than 100 events. The job writes a JSON report and a `model.monitoring` log event, and Prometheus text (`model_monitoring_score_psi`, `model_monitoring_csi{feature}`, `model_monitoring_shadow_psi`, `model_monitoring_status` and others) to a file or a Pushgateway. A shift is a finding and the job still exits 0.

Limits: the mart holds the current value, not the value at decision time, so a restated value looks like drift. The job needs the Secret `monitoring-clickhouse-reader`. `make k8s-monitoring-clickhouse-user` (env `MONITORING_CH_PASSWORD`) creates it together with the ClickHouse user `monitoring_reader`: read-only profile, `SELECT` on `application_mart` only, only the sha256 of the password goes into the ConfigMap `clickhouse-extra-users` (mounted into `users.d`). Vintage bad-rate monitoring and override monitoring are not built, because they need loan outcome data.

**Monitoring is domain logic, not a platform tool.** PSI, CSI and the decision mix live in `services/model-lifecycle/monitoring/`; the platform only provides Prometheus, Grafana and Alertmanager. We do not add Evidently. See [ADR-0023](../adr/0023-model-monitoring-without-evidently.md).

## Make targets

| Target | What it does |
|---|---|
| `build-triton` | Checks the FIL-only image exists in the Minikube daemon |
| `build-promoter`, `build-scoring`, `build-model-monitoring` | Build the images into the Minikube daemon |
| `k8s-model-buckets` | Buckets, five users, five Secrets (needs the ten `*_ACCESS_KEY` and `*_SECRET_KEY` variables) |
| `k8s-monitoring-clickhouse-user` | Read-only ClickHouse user and Secret for the monitoring job |
| `k8s-triton` | Deploys Triton (`TRITON_DEVICE=gpu` or `cpu`) |
| `k8s-promoter` | Deploys the promoter and its RBAC (`TRITON_DEVICE` must match) |
| `k8s-scoring` | Deploys the scoring Knative Service and the empty routing ConfigMap |
| `k8s-model-monitoring` | Deploys the lab monitoring CronJob, Pushgateway, scrape target and drift rules |

## Operator runbook

| Task | Action |
|---|---|
| Review | Open the run's `validation/validation.json`. Check AUC, calibration bins, KS and out-of-time evidence. Record any missing evidence and its reason. |
| Approve | The authorized model approver sets the model version tag `validation.approved` to `true` after review. |
| Promote | Set the MLflow alias `champion` to the approved version. Verify the routed version in Triton, scoring and one recorded decision using the [serving checks](../runbooks/scoring-down.md#verify-serving-and-the-recorded-outcome). |
| Shadow a candidate | Set alias `challenger`. Compare `shadow` against the decision in the recorded events. Remove the alias to stop |
| Roll back | Move alias `champion` back to the previous approved version and confirm propagation using the same serving checks. |
| Check | Promoter log events `model.promotion` and `model.promotion_rejected`. Triton `/v2/health/ready` and `/v2/models/credit_risk/versions/<v>/ready`. Triton metrics on port 8002. Scoring fallback count and missing-feature metrics. Monitoring report or `model_monitoring_*` gauges once a day |
| Rejected promotion | Read `reason`. Hash mismatch: the bundle changed after export, re-run training. Load error: check Triton logs and `config.pbtxt`. Validation failed: read `reasons` (missing tag, missing metrics, AUC or calibration), then fix the model or the tag. Parity failure: the bundle does not reproduce training, treat as a training bug. Routing is unchanged, so nothing is lost. Fix, re-export, set the alias again |

## Benchmark

The Triton microbenchmark below isolates model serving. The authenticated, whole-platform capacity result is documented in [the 2026-11-27 full-flow load test](../03-handoff/loadtest-2026-11-27-full-flow.md).

Measured 2026-11-27 on the lab host, one Minikube node (profile `mlops`), nothing else under load.

| Item | Value |
|---|---|
| Host | 24 cores, GPU NVIDIA GeForce RTX 3060 12 GB, driver 580.178.04 |
| Server | Triton from `crs/tritonserver-fil:26.10` (FIL backend), one replica, namespace `model-serving` |
| Model | `credit_risk` version 1 (champion): 723 trees, depth 4, 23 features. Version 2 (challenger) is loaded too, idle |
| Config written by the promoter | `max_batch_size: 1024`, `instance_group [{count: 1, kind: KIND_GPU, gpus: [0]}]` (`KIND_CPU` for the CPU run), `dynamic_batching {max_queue_delay_microseconds: 200}` (Triton reports `preferred_batch_size: [1024]`), `output__0` is `[2]`, `treeshap_output` is `[24]` |
| Pod resources | GPU variant: requests 1 CPU / 2 Gi, limits 4 CPU / 4 Gi / 1 GPU. CPU variant (`platform/ml/triton/cpu`): requests 2 CPU, limits 4 CPU. The 4-core limit is a CFS quota, not a pinning |
| Client | `scripts/bench/triton_bench.py`: Python `tritonclient` over gRPC, threads in one process, in a pod in namespace `kserve` (scoring image) on the same node, through the `triton` Service. Latency is measured per request on the client, so it includes serialisation, the Service hop and the network stack |
| Inputs | 1000 real rows: the `x__*` columns of `credit_risk/1/golden.parquet` in `model-bundles` (float32, no NaN). Each worker walks through different slices. A batch of 1024 repeats 24 of those rows |
| Run | 15 s per scenario after 10 warm-up requests (30 s for batch 1, concurrency 1). No request failed in any scenario |

"No SHAP" requests only `output__0`. "SHAP" requests `output__0` and `treeshap_output`.

### Single request, batch 1, concurrency 1 (30 s, 7300 requests per row on GPU)

| Device | Outputs | mean (ms) | p50 | p95 | p99 | req/s |
|---|---|---|---|---|---|---|
| GPU | no SHAP | 4.10 | 4.08 | 4.22 | 4.46 | 243.6 |
| GPU | SHAP | 4.11 | 4.09 | 4.23 | 4.46 | 243.0 |
| CPU (4 cores) | no SHAP | 17.29 | 2.41 | 88.38 | 93.13 | 57.8 |
| CPU (4 cores) | SHAP | 16.02 | 2.16 | 86.54 | 92.48 | 62.4 |

Asking for `treeshap_output` costs nothing this test can see at batch 1 and at 1024 rows: p50 differs by 0.01 ms (batch 1) and 0.1 ms (1024), rows/s by 1.5% or less, and GPU utilisation is identical. At 64 rows with concurrency 8 it did cost throughput, and repeatably: 810, 845 and 830 req/s without SHAP against 782, 782 and 762 with it in three runs (about 7 to 8%). The timing cannot show whether FIL skips SHAP when the output is not requested or always computes it. The scoring service always asks for both outputs, and the cost for one row is zero.

### Throughput by batch size

Rows per request is the batch. `rows/s` is `req/s` times the batch. GPU util is `nvidia-smi` utilisation sampled every 500 ms over the same window (30 samples per row), mean and max.

| Device | SHAP | Batch | Conc | mean (ms) | p50 | p95 | p99 | req/s | rows/s | GPU util mean / max (%) |
|---|---|---|---|---|---|---|---|---|---|---|
| GPU | no | 1 | 1 | 4.10 | 4.08 | 4.22 | 4.46 | 243.6 | 244 | 66 / 68 |
| GPU | no | 64 | 1 | 4.25 | 4.23 | 4.36 | 4.59 | 235.4 | 15065 | 68 / 69 |
| GPU | no | 1024 | 1 | 5.84 | 5.81 | 5.95 | 6.23 | 171.3 | 175414 | 80 / 81 |
| GPU | no | 1 | 8 | 8.96 | 7.60 | 11.29 | 11.59 | 893.0 | 893 | 74 / 80 |
| GPU | no | 64 | 8 | 9.63 | 8.54 | 12.45 | 12.82 | 830.1 | 53124 | 76 / 77 |
| GPU | no | 1024 | 8 | 45.40 | 45.34 | 46.26 | 46.80 | 176.0 | 180191 | 83 / 83 |
| GPU | yes | 1 | 1 | 4.11 | 4.09 | 4.23 | 4.46 | 243.0 | 243 | 67 / 68 |
| GPU | yes | 64 | 1 | 4.26 | 4.24 | 4.36 | 4.62 | 234.9 | 15034 | 68 / 69 |
| GPU | yes | 1024 | 1 | 5.91 | 5.90 | 6.04 | 6.28 | 169.1 | 173170 | 79 / 80 |
| GPU | yes | 1 | 8 | 9.09 | 7.64 | 11.33 | 11.66 | 880.1 | 880 | 74 / 80 |
| GPU | yes | 64 | 8 | 10.49 | 12.30 | 12.53 | 12.72 | 762.1 | 48772 | 76 / 76 |
| GPU | yes | 1024 | 8 | 45.59 | 45.50 | 46.09 | 47.33 | 175.2 | 179427 | 83 / 83 |
| CPU | no | 1 | 1 | 17.16 | 2.37 | 87.89 | 93.54 | 58.3 | 58 | |
| CPU | no | 64 | 1 | 29.52 | 3.95 | 99.81 | 104.15 | 33.9 | 2168 | |
| CPU | no | 1024 | 1 | 96.59 | 97.70 | 190.17 | 193.61 | 10.4 | 10601 | |
| CPU | no | 1 | 8 | 56.62 | 79.02 | 127.09 | 199.48 | 141.3 | 141 | |
| CPU | no | 64 | 8 | 90.23 | 96.87 | 187.80 | 203.85 | 88.7 | 5674 | |
| CPU | no | 1024 | 8 | 627.58 | 605.75 | 777.73 | 884.37 | 12.4 | 12742 | |
| CPU | yes | 1 | 1 | 16.84 | 2.15 | 88.11 | 93.07 | 59.4 | 59 | |
| CPU | yes | 64 | 1 | 23.93 | 3.00 | 96.95 | 101.91 | 41.8 | 2675 | |
| CPU | yes | 1024 | 1 | 97.12 | 97.77 | 186.15 | 192.59 | 10.3 | 10544 | |
| CPU | yes | 1 | 8 | 57.13 | 78.38 | 177.49 | 193.65 | 140.0 | 140 | |
| CPU | yes | 64 | 8 | 89.12 | 96.21 | 195.52 | 204.39 | 89.8 | 5745 | |
| CPU | yes | 1024 | 8 | 620.77 | 604.06 | 785.05 | 897.78 | 12.5 | 12774 | |

`max_batch_size` is 1024, so the largest batch tested is the largest the server accepts in one request. Dynamic batching does not merge requests that already fill the maximum: the batch 1024 rows at concurrency 8 take 45 ms because the requests queue behind one instance (one model instance executes one batch at a time), and the 180k rows/s ceiling is the same at concurrency 1 and 8. The Python client with threads is not the limit there (a request is a few large calls), but at batch 1 and concurrency 8 it may be, so the batch 1 throughput of 880 to 890 req/s is a lower bound for the server. A second instance (`count: 2`) was not tried.

GPU memory used by Triton: 205 MiB at idle with both versions loaded (the CUDA context and the two models, `nvidia-smi`), 209 to 211 MiB under every load shown above. GPU utilisation at idle is 0%. FIL on the GPU is nowhere near the 12 GB: memory is not the constraint for this model, and a model this small leaves the GPU free for a second instance or other models.

The CPU rows have a bimodal latency. At concurrency 1 and batch 1 the median is 2.2 to 2.4 ms and p95 is 87 to 88 ms. The tail is the CFS quota: Triton runs many FIL and gRPC threads inside a 4-core limit, and a closed loop at full speed uses the quota in the first part of each 100 ms period and then waits for the next one. It is a property of this limit and this load shape, not of the model. The quota is why the CPU p99 exceeds 90 ms in a tight loop but not in the scoring runs below, where requests arrive more slowly.

### Scoring service, end to end

`POST /v1/score-by-id` of one scoring pod through `kubectl port-forward` from the lab host (20 s, the same two applications, shadow on: version 2 is scored next to version 1, Feast lookup, transform, policy). The port-forward adds some milliseconds and has its own connection limits. In the first GPU run at concurrency 8 ten of 4220 requests failed on the client with no error in the scoring or queue-proxy logs. The repeat had none, so the cause is most likely the port-forward, not proven.

| Triton device | Concurrency | requests | mean (ms) | p50 | p95 | p99 | req/s |
|---|---|---|---|---|---|---|---|
| GPU | 1 | 1476 | 13.52 | 13.48 | 14.39 | 15.07 | 73.8 |
| GPU | 8 | 5432 | 29.45 | 28.93 | 36.56 | 40.70 | 271.4 |
| CPU | 1 | 3316 | 6.01 | 5.84 | 6.97 | 9.70 | 165.8 |
| CPU | 8 | 6714 | 23.81 | 24.22 | 31.66 | 37.08 | 335.6 |

### Application, submit to decision

20 self-service applications through the Loan API (`scripts/bench/submit_applications.py`, three seconds apart, Triton on the GPU, version 1 champion), against the decision rows in `application_status_log`. The time is from the response of `POST /api/v1/applications` to the `created_at` of the decision-recorder row. The stage times are the Kafka record timestamps of `hc.applications.public.loan_applications` (Debezium), `hc.feature_ready` and `hc.scoring`.

One application can produce up to three `feature_ready` events (`application`, `dwh`, `external`), each followed by a scoring and a decision row. These new applications had one event in 10 of 20 cases, two in 8 and three in 2 within the 25 s wait (two of the two-event cases were `external` twice with no `application` event), because the DWH and bureau data exist only for known customers (assumed, not checked). The first decision is the one made on the application features. The last decision is the one after the final `feature_ready` of that application.

| Stage | p50 (s) | p95 (s) | max (s) |
|---|---|---|---|
| Submit response (API, ms) | 0.009 | 0.010 | 0.019 |
| Submit response to CDC record (Debezium) | -0.001 | -0.001 | 0.000 |
| CDC record to first `feature_ready` (Flink) | 1.599 | 1.964 | 2.218 |
| First `feature_ready` to scoring event | 0.019 | 0.117 | 0.171 |
| Scoring event to decision row (recorder insert) | 0.005 | 0.009 | 0.044 |
| Submit to first decision | 1.625 | 2.107 | 2.242 |
| Submit to last decision | 2.302 | 3.469 | 3.566 |

The CDC record carries a timestamp 1 ms before the API response, so the commit and Debezium are not a measurable stage. Nearly all the time to the first decision (1.6 s of 1.625 s at p50) is the Flink feature job between the CDC record and the first `feature_ready` event. Scoring itself, from the event to the decision row, is about 24 ms at p50 and about 0.2 s at the maximum. Late `external` events arrive 1.4 to 3.5 s after the CDC record, and they add the later decisions. The per-application listing showed the Flink delay between 0.4 and 2.0 s for the first event.

### Reading

- Latency at low load: the GPU costs a fixed 4.1 ms per request even at batch 1 (a fixed cost per call, since 64 rows cost 4.2 ms, probably launch and synchronisation, not profiled), with a p99 within 0.4 ms of the median. The CPU is faster at the median (2.2 to 2.4 ms for batch 1, 3 to 4 ms for 64 rows) and in the scoring path (p50 5.8 ms against 13.5 ms, because the scoring request makes two Triton calls, champion and shadow), but its p95 and p99 depend on the CPU quota and reach 90 ms in a tight loop.
- Throughput: the GPU wins from about 64 rows per request: 15k against 2k rows/s at concurrency 1, 53k against 5.7k at concurrency 8, and 175k to 180k against 10.6k to 12.8k at 1024 rows, which is 14 to 17 times. At batch 1 and concurrency 8 the GPU gives 880 to 890 req/s against 140 req/s.
- The online path of this system scores one application at a time (batch 1, a few requests a second). For that the CPU variant has the better median, and the GPU has the better and flatter tail under load. Neither matters for the decision latency: the Flink job takes 1.6 s, and scoring is a few milliseconds of it. The GPU becomes the right choice for batch rescoring and any use with more than about a few hundred rows per second. The GPU stays the default (`TRITON_DEVICE=gpu`): a flat p99 under concurrency and headroom for batch and shadow load. A single GPU is still a single point of failure: scoring sends applications to manual review when Triton is down, and `TRITON_DEVICE=cpu` is the documented way to keep running without the GPU. Switching device took about 45 s each way (rollout of Triton and the promoter, which rewrote `config.pbtxt` to `KIND_CPU`/`KIND_GPU` and reloaded both versions) and routing kept the same champion and challenger.
- Not tested: more than one instance, a CPU limit above 4 cores (the host has 24), FIL `transfer_threshold`, and a client in another namespace behind the NetworkPolicy (the Triton metrics port 8002 is not reachable from `kserve`, so GPU numbers came from `nvidia-smi` on the host).

Reproduce: `scripts/bench/triton_bench.py` (run in a pod, rows as `.npy`), `scripts/bench/gpu_window.py` (cut `nvidia-smi` samples by scenario window), `scripts/bench/score_bench.py`, `scripts/bench/submit_applications.py` with `scripts/bench/e2e_collect.sh` and `e2e_breakdown.py`.

### Full flow under load

The whole platform, driven through the authenticated API at a fixed arrival rate, first sustained 50 applications per second (2026-11-27: ClickHouse saturated at 4 of 4 cores on full-table lookups). After the bottleneck fixes (sort keys, one record per application, edge-triggered readiness, one automated decision) it sustains 100 per second with a submit-to-first-decision p50 of 3.2 s (p95 3.9 s), unchanged from the first to the last third of a 10-minute hold, and ClickHouse peaks at 1.2 of 4 cores. At 150 per second the API tier (2 pods at 0.5 CPU) is the first limit; Triton peaked at 1.0 CPU and 75 % GPU utilisation and is not the limit. Details, per-step numbers and next fixes: [Full-flow load test after the fixes, 2026-11-28](../03-handoff/loadtest-2026-11-28-after-fixes.md) and the [baseline, 2026-11-27](../03-handoff/loadtest-2026-11-27-full-flow.md).
