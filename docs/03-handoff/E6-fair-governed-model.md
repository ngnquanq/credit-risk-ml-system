# E6: Fair, governed credit model

| Epic | Outcome / KPI | Baseline → target | Size | Depends on |
|---|---|---|---|---|
| [E6 Governed model](../02-product/epics.md#e6-fair-governed-credit-model) | [O3](../01-business/business-outcomes.md#o3-we-lend-to-good-risks-and-decline-bad-ones) risk quality; [O4](../01-business/business-outcomes.md#o4-lending-is-fair) fair lending; [O6](../01-business/business-outcomes.md#o6-model-and-platform-changes-ship-safely) safe model change | Gender is a model input; three training paths with different features; no fairness evidence, model card or lineage → no protected inputs, one recipe, `dir_gender` and a model card per version, gate on AUC regression | M | [E2 Feature parity](../02-product/epics.md#e2-feature-engineering-with-trainingserving-parity) (catalog) |

> **Proposed change ([ADR-0016](../adr/0016-training-data-lineage-and-reproducible-models.md)).** This package builds around a dated snapshot in training MinIO and the tag `data_snapshot_id`. If the ADR is accepted, the training data is identified by a lineage record (dataset digest, data window, dbt run, code commit) instead, every run's de-identified frame is kept only until a staging period ends, and data is kept for good only for versions that serve. §4, §5 and AC6 then change as described in the [E7 package](E7-model-lineage.md). Nothing below has been changed yet.

## 1. Why

- **Disparate treatment.** `CODE_GENDER` is one of the 24 inputs. Using it in credit decisions is disparate treatment, so it must go (NIST AI 100-1 §3.7; F-07 reversed).
- **Three training paths.** The CLI, the notebook and Kubeflow train different models. Kubeflow even uses `SK_ID_CURR` as a feature (F-08).
- **Missing dataset builder.** The dataset the README trains on, `complete_feature_dataset.csv`, is not built by anything in the repository.
- **No governance artifacts.** No artifact says why the threshold is 0.3, how the model behaves per group, or which commit and data produced it.

## 2. Scope

**In**
- **Dataset builder:** one SQL over the dbt marts gives a versioned snapshot in training MinIO, used by every path.
- **Training recipe:** `fit / evaluate / register`, with features from the catalog and protected features excluded.
- **Offline bias audit:** disparate impact ratio by gender, and a proxy scan.
- **Model card and threshold rationale,** logged as MLflow artifacts.
- **Registration gate:** catalog check and required tags; the AUC criteria are enforced at champion promotion (see "Model quality criteria" at the end of this page).
- **Train and register** a `v2-no-gender` candidate with 23 inputs. Before
  promoting it from a 24-input champion, follow the [feature-set migration and
  rollback prerequisites](#9-rollout-rollback-observability).

**Out**
- SHAP reason codes per decision (follow-up to [E5 Decision delivery](../02-product/epics.md#e5-decision-delivery-and-status-tracking)).
- Automated scheduled retraining.

## 3. Today

**Update 2026-11-27 ([ADR-0018](../adr/0018-serve-the-model-with-triton.md)).** Promotion is two human steps. A reviewer reads `validation/validation.json` of the run and tags the model version `validation.approved=true`. Then the human sets MLflow alias `champion`. The promoter refuses a champion without the tag, without validation metrics, with `val_auc` below 0.70 or with a calibration gap above 0.02 (starting values, configurable, not from a source). Out-of-time validation is not available because the training table has no application date. For versions on the same serving contract, rollback moves the alias back to the previous version kept loaded by the promoter. Not built: vintage and override monitoring, which need loan outcome data. A `challenger` alias is shadow scored only. Steps in [model serving](../architecture/model-serving.md).

As-built views: [`L2-5-Model-Lifecycle`](../architecture/c4/docs/images/L2-5-Model-Lifecycle.svg), [`D6-Train-and-Register`](../architecture/c4/docs/images/D6-Train-and-Register.svg) and [`L3-Training-Pipeline`](../architecture/c4/docs/images/L3-Training-Pipeline.svg).

```mermaid
flowchart LR
    CSV[(complete_feature_dataset.csv<br/>no builder in repo)] --> CLI[train_register.py<br/>24 features incl. CODE_GENDER]
    CSV --> NB[model_pipeline.py<br/>same list, copied]
    SNAP[(snapshot: mart_application + TARGET)] --> KFP[KFP train_and_register<br/>all columns incl. SK_ID_CURR]
    CLI --> ML[(MLflow)]
    KFP --> ML
    classDef bad stroke:#d62728,stroke-width:2px,color:#d62728;
    class CSV,CLI,KFP bad
```

## 4. Target design

### 4.1 C4

Container view [`T-E6-Governed-Model`](../architecture/c4/docs/images/T-E6-Governed-Model.svg). The training recipe and the feature catalog are dashed green.

[Full Structurizr view · T-E6-Governed-Model](../architecture/c4/docs/images/T-E6-Governed-Model.svg)

### 4.2 Module interface (UML)

```mermaid
classDiagram
    direction LR
    class TrainingRecipe {
        <<services/model-lifecycle/training/recipe.py>>
        +build_dataset(snapshot_uri) Dataset
        +fit(ds: Dataset, cfg: TrainingConfig) FittedModel
        +evaluate(model, ds) Evaluation
        +register(model, eval, ds, cfg) ModelVersionRef
    }
    class TrainingConfig {
        <<dataclass, from YAML>>
        +model_type: xgboost or catboost
        +params: dict
        +calibration: str or None
        +threshold: float
        +seed: int
    }
    class Dataset {
        +X: DataFrame
        +y: Series
        +audit: DataFrame
        +snapshot_id: str
        +feature_set_sha256: str
    }
    class Evaluation {
        +auc: float
        +auc_pr: float
        +brier: float
        +ece: float
        +by_group: dict
        +dir_gender: float
        +proxy_scan: dict
    }
    class RegistrationGate {
        <<services/model-lifecycle/training/gate.py>>
        +check(eval, prod_auc, catalog_check) GateResult
    }
    TrainingRecipe ..> Dataset
    TrainingRecipe ..> Evaluation
    TrainingRecipe --> RegistrationGate : before register
    TrainingRecipe --> FeatureCatalog : load_feature_set, check_set
    class FeatureCatalog {
        <<E2>>
    }
```

`Dataset.audit` holds protected attributes (`CODE_GENDER`) **aligned row by row but never passed to `fit`**. Only `evaluate` reads it.

### 4.3 Behaviour

```mermaid
sequenceDiagram
    autonumber
    actor DS as Data scientist
    participant CH as ClickHouse marts
    participant TM as training MinIO
    participant R as TrainingRecipe
    participant FC as FeatureCatalog
    participant G as RegistrationGate
    participant ML as MLflow

    DS->>CH: make k8s-export-training-snapshot (builder SQL, ds=<date>)
    CH->>TM: snapshots/ds=YYYY-MM-DD/train.parquet + manifest.json
    DS->>R: python -m training.train --config cfg.yaml (or KFP component, same call)
    R->>TM: build_dataset(snapshot_uri)
    R->>FC: load_feature_set(v2-no-gender), check_set
    R->>R: split X (model inputs) / audit (protected) / y
    R->>R: fit
    R->>R: evaluate: AUC, PR, Brier, ECE, metrics by gender, DIR, proxy scan
    R->>ML: get current Production AUC
    R->>G: check(eval, prod_auc, catalog.check_set(feature_set))
    alt gate passes
        R->>ML: log model, feast_metadata, model_card.md, threshold_policy.md
        R->>ML: tags git_commit, data_snapshot_id, feature_set_sha256, dir_gender
        R->>ML: register version (stage None)
    else AUC regression or protected feature
        G-->>DS: fail with reason, nothing registered
    end
    Note over DS,ML: promotion to Production stays a human action (triggers E7)
```

## 5. Data contracts

**Snapshot** `s3://training-data/snapshots/ds=YYYY-MM-DD/`

| File | Content |
|---|---|
| `train.parquet` | `SK_ID_CURR`, `TARGET`, all catalog `model_input` columns, and the protected `CODE_GENDER` (audit only) |
| `manifest.json` | `{"snapshot_id","created_at","row_count","feature_set_sha256","sql_sha256"}` |

Builder SQL: `mart_application` ⋈ `mart_application_train` ⋈ `external_score` ⋈ `mart_bureau_features` ⋈ `mart_previous_application` ⋈ `mart_pos_cash_balance` ⋈ `mart_credit_card_balance` on `SK_ID_CURR` (left joins after the train join).

**Registration gate**

| Rule | Fails when |
|---|---|
| No regression | Optional, off by default: when `max_auc_regression` (env `VALIDATION_MAX_AUC_REGRESSION`) is set, champion promotion refuses a `val_auc` more than that far below the serving champion's. The tolerance is the risk owner's choice; there is no value in the repository or in the sources reviewed. Not yet covered: paired confidence interval, shared frozen holdout |
| Floor | Champion promotion only: `val_auc < min_auc` (default 0.70); registration has no AUC floor |
| Catalog | any model feature missing from the catalog, or any protected feature used |
| Fairness | `dir_gender < 0.80` → **does not fail**; registers with tag `fairness_review_required=true` |

**MLflow artifacts and tags per version**

| Kind | Name |
|---|---|
| tags | `git_commit`, `data_snapshot_id`, `feature_set_sha256`, `dir_gender`, `fairness_review_required` |
| artifacts | `model/`, `feast_metadata.yaml` (with `feature_set_sha256`), `model_card.md`, `threshold_policy.md`, `evaluation.json` |
| input example | none; the model is registered with a schema-only signature so no row of data is stored ([E9 Security baseline](../02-product/epics.md#e9-security-baseline)) |

**`model_card.md` sections:** intended use and out-of-scope uses; training data (snapshot id, rows, default rate); features (count, groups, protected excluded); performance overall and by gender; calibration; threshold and bands (link to the policy); known limitations; versions.

**`threshold_policy.md`:** cost assumptions (loss given default vs. lost margin), expected loss as a function of the threshold, the chosen review band ([E5 Decision delivery](../02-product/epics.md#e5-decision-delivery-and-status-tracking): 0.25–0.35) and its justification.

## 6. Change list

| File | Change |
|---|---|
| `services/model-lifecycle/training/recipe.py`, `gate.py`, `fairness.py`, `model_card.py`, `train.py` (CLI) | **new** |
| `services/model-lifecycle/training/train_register.py` | delete (replaced by `train.py`, which uses the recipe) |
| `services/model-lifecycle/training/model_pipeline.py` | tuning only; calls `recipe.fit/evaluate`; writes `TrainingConfig` YAML |
| `services/model-lifecycle/pipeline/pipeline.py` | `train_and_register` calls the recipe; recompile `training_pipeline.yaml` |
| `Makefile` `k8s-export-training-snapshot` | builder SQL; parquet + manifest; `ds` parameter instead of the hard-coded date |
| `README.md` Results, Quick Start | 23 features, gender-free, snapshot-based quick start |

## 7. Acceptance criteria → tests

| # | Given / When / Then | Test |
|---|---|---|
| AC1 | Given the catalog when building X then no protected column is in X, and `CODE_GENDER` is in `audit` | `tests/unit/training/test_recipe.py` |
| AC2 | Given predictions and groups with approval rates 0.6 vs 0.4 then `dir_gender = 0.667` | `test_fairness.py` |
| AC3 | Not implemented as code: no check compares a candidate with the Production AUC (see "Model quality criteria"); the paired comparison is a manual control | release checklist 2.1 |
| AC4 | Given a feature list with `CODE_GENDER` then the gate fails with `protected_used` | `test_gate.py` |
| AC5 | Given a synthetic 2,000-row dataset when CLI and KFP paths train with the same config and seed then the feature lists and metrics are equal | `test_recipe.py::test_entrypoints_equivalent` |
| AC6 | Given a registered version then tags `git_commit`, `data_snapshot_id`, `feature_set_sha256` exist and `model_card.md` is an artifact | `test_recipe.py` with a local file-store MLflow |
| AC7 | Given the real snapshot when retraining without gender then AUC is at or above the promotion floor (`min_auc`, default 0.70) and the card shows by-gender metrics | manual run, numbers recorded in the PR |

## 8. Test plan by layer

| Layer | What |
|---|---|
| Pure logic | fairness metrics, gate rules, card rendering |
| Module interface | recipe on a small synthetic dataset with a local MLflow file store (`mlruns/` in a tmp dir): no mocks of MLflow |
| Manual | full retrain on the snapshot, recorded |
| Delete | none today (no training tests exist) |

## 9. Rollout, rollback, observability

1. Export the snapshot.
2. Train and register the `v2-no-gender` candidate.
3. Review the model card and check `fairness_review_required`.
4. For versions on the same serving contract, promote in MLflow.
   [E7](../02-product/epics.md#e7-automated-traceable-model-promotion) deploys it.

For a 24-to-23-input migration, assign the candidate the MLflow challenger alias. The promoter creates the 23-input Triton configuration and pins its versioned bundle in the challenger route. Check that Feast serves its ordered inputs and that the bundle passes golden-record parity before reviewing shadow scores.

Before cutover, verify that the old route can still load and score, and retain its Feast inputs through the rollback window. To roll back, move the MLflow champion alias back to the previous version. The promoter reuses that version's Triton model and bundle. Verify scoring health and monitoring on the restored version.

Signal: the scoring health endpoint shows the new version; decision events carry `model_version` ([E5 Decision delivery](../02-product/epics.md#e5-decision-delivery-and-status-tracking)).

## 10. Risks and open questions

| Item | Owner | Note |
|---|---|---|
| AUC may drop slightly without gender | risk owner | Expected and acceptable; the promotion floor is `min_auc` (default 0.70) |
| Proxies (for example `NAME_INCOME_TYPE = Maternity leave`) | data scientist | The proxy scan reports mutual information with gender; dropping a proxy is a human decision recorded in the card |
| Cost figures for the threshold policy | risk owner | Placeholder assumptions until provided |

## Model quality criteria: what each stage enforces today

| Stage | Where | Criterion | Enforced by |
|---|---|---|---|
| Registration | `train_register` / model checks | Directional probes and per-slice AUC floors (`validation.model_checks`) are logged; a failure is recorded, registration proceeds | Logged, not blocking |
| Champion promotion | `validation/gate.py`, run by the promoter | `val_auc >= min_auc` (default 0.70), calibration gap, model checks not `failed`, `validation.approved`, dual-key sign-off | Code |
| Release | `docs/release/checklist.md` row 2.1 | Same as the champion gate, plus a manual paired comparison against Production on the same frozen holdout | Reviewer |

Business outcome O3 says AUC never drops below the current production model. The gate can now bound a relative drop (`max_auc_regression`), but the setting is off until the risk owner chooses a value, so by default no code checks it: the earlier wording "Production minus 0.005, floor 0.72" was not implemented. The risk owner must decide the allowed regression (zero, or an explicit tolerance and floor). Until then the paired comparison in the release checklist is the control, and a candidate is not promoted on the absolute floor alone.
