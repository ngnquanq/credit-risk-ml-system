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
| Triton | `platform/ml/k8s/triton/` | One Deployment in `model-serving`, FIL backend, explicit model control |
| Scoring | `services/scoring/` | One Knative Service. Feast, `transform`, Triton, policy |
| Monitoring | `services/model-lifecycle/monitoring/` | Daily CronJob in `kserve`: PSI, CSI, shadow comparison, decision mix |
| Bundle storage | `platform/ml/k8s/model-serving/bundle-storage` | MinIO `serving-minio.model-serving:9000` |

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

Version folders are write-once. The promoter never overwrites one and never deletes. `make k8s-model-buckets` creates the buckets (also `feast-registry`), five MinIO users and the Secrets through `platform/ml/k8s/model-serving/provision-buckets.sh`. Keys come from environment variables and are never printed. Credentials are separate Secrets:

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

The `versions` list is sorted by number, not by role. `instance_group` is `KIND_CPU` when the promoter runs with `TRITON_DEVICE=cpu`. The CPU variant of the Deployment is `platform/ml/k8s/triton/cpu`.

Triton starts with `--model-repository=s3://http://serving-minio.model-serving.svc.cluster.local:9000/triton-models --model-control-mode=explicit --load-model=credit_risk --strict-model-config=true --exit-on-error=false --strict-readiness=false`. The `s3://http://host:port/bucket` form works against MinIO (confirmed: Triton read the empty bucket at start and loaded version 1 later). The repository can be empty at first start, and the pod is Ready without a model so that the promoter can reach it and load one. Requests always name `model_version`. The default version is never used.

## `routing.json`

ConfigMap `scoring-routing` in namespace `kserve`, key `routing.json`. Only the promoter writes it, and only after the parity gate passes. The ConfigMap is created empty by the scoring manifests, on purpose, so that re-applying them never overwrites what the promoter wrote. Until the first promotion scoring sees no champion and sends every application to manual review. Scoring reads the key from a mounted file (`/etc/scoring/routing/routing.json`, checked every 5 s). The file is a ConfigMap volume, so the kubelet decides when it changes inside the pod. In the lab run the champion switch reached one scoring pod about 35 s after the promoter wrote it and the rollback was still not visible in that pod 45 s after the write. Treat the switch time as the promoter cycle (up to 15 s) plus up to about two minutes of ConfigMap propagation. Both versions stay loaded, so no request fails in between.

```json
{
  "model": "credit_risk",
  "champion": "7",
  "challenger": "8",
  "previous": "6",
  "updated_at": "2026-11-27T09:30:00Z",
  "manifests": {"6": "<sha256>", "7": "<sha256>", "8": "<sha256>"}
}
```

`challenger` and `previous` may be `null`. Scoring reloads its bundle cache when the ConfigMap changes.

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
| One input width | A version whose `n_features` differs from the champion is rejected. A new feature set needs a new model name |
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

Discrimination and calibration are checked separately because a model can rank well and still be badly calibrated (Siddiqi, via NotebookLM). The thresholds are configuration in `validation/gate.py` (`VALIDATION_MIN_AUC`, `VALIDATION_MAX_CALIBRATION_GAP`, `VALIDATION_REQUIRE_APPROVAL`). In the code as built the promoter does not yet read these variables and uses the defaults.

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

| Output | Definition |
|---|---|
| Score PSI | Champion probabilities against `score_bins` |
| CSI per input | Raw values of the scored applicants against `feature_bins`, plus the missing rate. Raw values come from ClickHouse `application_mart` (`mart_application`, `mart_bureau_features`), read-only. Inputs that exist only in Feast are listed as unavailable |
| Shadow | PSI of shadow against champion probabilities, and the share of events where both chose the same band |
| Decision mix | Approval, reject, manual review and unavailable rates, mean probability |

Status: `stable` below 0.10, `investigate` from 0.10 to 0.25, `shift` above 0.25 (Siddiqi, via NotebookLM). `insufficient_data` when fewer than 100 events. The job writes a JSON report and a `model.monitoring` log event, and Prometheus text (`model_monitoring_score_psi`, `model_monitoring_csi{feature}`, `model_monitoring_shadow_psi`, `model_monitoring_status` and others) to a file or a Pushgateway. A shift is a finding and the job still exits 0.

Limits: the mart holds the current value, not the value at decision time, so a restated value looks like drift. The job needs the Secret `monitoring-clickhouse-reader`. `make k8s-monitoring-clickhouse-user` (env `MONITORING_CH_PASSWORD`) creates it together with the ClickHouse user `monitoring_reader`: read-only profile, `SELECT` on `application_mart` only, only the sha256 of the password goes into the ConfigMap `clickhouse-extra-users` (mounted into `users.d`). Vintage bad-rate monitoring and override monitoring are not built, because they need loan outcome data.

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
| `k8s-model-monitoring` | Deploys the monitoring CronJob |

## Operator runbook

| Task | Action |
|---|---|
| Review | Open `validation/validation.json` of the run. Check AUC, calibration bins, KS and that `out_of_time.available` is false and why |
| Approve | Set the model version tag `validation.approved` to `true` |
| Promote | Set MLflow alias `champion` to the approved version. The promoter does the rest within about 15 s plus load time |
| Shadow a candidate | Set alias `challenger`. Compare `shadow` against the decision in the recorded events. Remove the alias to stop |
| Roll back | Move alias `champion` back to the previous version. It is still loaded, so the switch is immediate |
| Check | Promoter log events `model.promotion` and `model.promotion_rejected`. Triton `/v2/health/ready` and `/v2/models/credit_risk/versions/<v>/ready`. Triton metrics on port 8002. Scoring fallback count and missing-feature metrics. Monitoring report or `model_monitoring_*` gauges once a day |
| Rejected promotion | Read `reason`. Hash mismatch: the bundle changed after export, re-run training. Load error: check Triton logs and `config.pbtxt`. Validation failed: read `reasons` (missing tag, missing metrics, AUC or calibration), then fix the model or the tag. Parity failure: the bundle does not reproduce training, treat as a training bug. Routing is unchanged, so nothing is lost. Fix, re-export, set the alias again |

## Benchmark

Measured 2026-11-27 on the lab host (RTX 3060 12 GB, 24 cores, Minikube, one Triton replica, model `credit_risk` v1: 723 trees, depth 4, 23 features, FIL with `treeshap_output`). Client: a Python gRPC load generator (`tritonclient`) in a pod in `kserve`, 12 s per row after warm-up, random inputs, both outputs requested. `perf_analyzer` was not used because its image is large. A Python client limits the throughput at high concurrency, so the throughput is a lower bound for the server. The CPU variant has the limits of `platform/ml/k8s/triton/cpu` (4 cores) and Triton batches dynamically (`max_queue_delay_microseconds: 200`).

| Instance | Rows per request | Concurrency | p50 (ms) | p99 (ms) | Requests/s | Rows/s |
|---|---|---|---|---|---|---|
| KIND_GPU | 1 | 1 | 4.07 | 4.44 | 241 | 241 |
| KIND_GPU | 1 | 4 | 7.43 | 7.99 | 588 | 588 |
| KIND_GPU | 1 | 16 | 11.27 | 12.07 | 1471 | 1471 |
| KIND_GPU | 32 | 1 | 4.15 | 4.53 | 238 | 7616 |
| KIND_GPU | 32 | 4 | 7.73 | 8.18 | 512 | 16374 |
| KIND_GPU | 32 | 16 | 12.33 | 13.13 | 1344 | 42996 |
| KIND_CPU | 1 | 1 | 2.92 | 92.83 | 53 | 53 |
| KIND_CPU | 1 | 4 | 6.78 | 187.92 | 85 | 85 |
| KIND_CPU | 1 | 16 | 92.97 | 279.71 | 183 | 183 |
| KIND_CPU | 32 | 1 | 2.00 | 103.02 | 45 | 1446 |
| KIND_CPU | 32 | 4 | 10.56 | 194.56 | 79 | 2517 |
| KIND_CPU | 32 | 16 | 96.98 | 216.87 | 139 | 4451 |

End to end, `/v1/score-by-id` through a port-forward to one scoring pod (Feast lookup, transform, Triton for champion and shadow, policy) took p50 13.4 ms and p99 14.5 ms over 280 requests.

Reading: the CPU variant has a good median at low load but a p99 of 90 to 280 ms (CPU throttling at the 4-core limit with 723 trees), against 4 to 13 ms flat on the GPU. The GPU is the default (`TRITON_DEVICE=gpu`). A single GPU is still a single point of failure: the scoring fallback sends applications to manual review when Triton is down, and the CPU overlay is the documented way to run on without the GPU at a much worse p99. FIL `transfer_threshold` was not tuned.
