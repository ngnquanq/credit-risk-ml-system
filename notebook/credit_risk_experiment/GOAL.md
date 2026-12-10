# Goal: ROC AUC of at least 0.85 on data the model has never seen

**Target:** 0.85 on the sealed set (49,202 applications, `protocol.py`). The goal is kept as set by the owner.
**Rule that keeps it honest:** the number only counts if it comes from the protocol below. If the best honest result stays under 0.85, the report says so and states the gap.

## Where we stand (2026-11-23)

| Evidence | ROC AUC | Notes |
|---|---|---|
| Earlier holdout (61,503 rows), best blend | 0.7890 | Scored after almost every change, so slightly optimistic. Now **burned**: never the final number |
| Out-of-fold on dev, three-model blend | 0.7855 | Selection score, fair |
| Kaggle 2018, 2nd place, private leaderboard | 0.8056 | Time-based public/private split, 7,000+ features and NN + LightGBM stacks |
| **Target** | **0.85** | About +0.06 over our best honest number, and +0.044 over the 2018 winners' public-test results |

Reaching 0.85 would beat the competition winners by a wide margin on the same data. It is possible only if our random split is easier than the competition's time-based split, or if there is a real signal nobody used. Both are testable, and the second is the reason to try. A jump to 0.85 from one change is more likely leakage than progress, so a large jump triggers the leakage checklist before it is believed.

## Progress log (honest numbers only)

| Date | Recipe | CV AUC (dev, 5-fold) | Sealed AUC | Look |
|---|---|---|---|---|
| 2026-11-23 | XGBoost, 253 features (earlier session's set) | 0.7839 | not scored | |
| 2026-11-23 | XGBoost, 293 features (+40 label-free) | 0.7849 | not scored | |
| 2026-11-23 | LightGBM colsample 0.2, 293 features | 0.7874 | **0.7882** | 1 (`m1-lgb-wide-293`) |
| 2026-11-23 | LightGBM DART, 293 features | 0.7837 | not scored | |
| 2026-11-23 | Blend of the three (nested weights) | 0.7875 | not scored | |
| 2026-11-23 | LightGBM + 38 life-event features (late-payment onset, card-use jump, credit burst, loans closed) | 0.7874 | not scored | |
| 2026-11-23 | MLP (RankGauss + embeddings, 2 seeds), 293 features | 0.7723 | not scored | |
| 2026-11-23 | MLP, 331 features (with events) | 0.7715 | not scored | |
| 2026-11-23 | Blend LightGBM + XGBoost + MLP (nested weights) | 0.7877 | not scored | |
| 2026-11-23 | LightGBM shallow trees (depth 5, colsample 0.3, lr 0.015) | 0.7873 | not scored | |
| 2026-11-23 | LightGBM very slow (depth 4, lr 0.008) | 0.7868 | not scored | |
| 2026-11-23 | **LightGBM + record-level stacking** (previous loans and bureau credits scored per record, aggregated per applicant; out-of-fold) | **0.7900** | not scored | all 5 folds above the same model without it (+0.0014 to +0.0038) |
| 2026-11-23 | LightGBM + record-level stacking over five sources (previous loans, bureau credits, POS, instalments, cards) | **0.7906** | **0.7926** | 2 (`m2-stack5`, 3 seeds) |
| 2026-11-23 | Stacked + nearest-neighbour target means (500 neighbours in external-score space) | 0.7900 | not scored | no gain (-0.0006), dropped |
| 2026-11-23 | Stacked features, three tree families blended (nested weights) | 0.7910 | not scored | +0.0004 over the best single model, not worth a look |
| 2026-11-23 | **Kaggle late submission**, LightGBM colsample 0.2, 293 features, fit on all labelled rows, 3 seeds | CV 0.7874 | **public 0.79462, private 0.79032** (Kaggle's own test labels) | 1 submission only |

Outside events (unemployment, inflation, holidays) cannot be joined: the data has only times relative to the application, no absolute dates and no place. Events derived from each customer's own history added nothing (0.7874 with and without). The MLP is a different learner (rank correlation with the trees 0.91) but 0.015 weaker, and adds +0.0003 in a blend.

Persistent misses: 1,053 defaulters (6.6%) are ranked in the safest 40% by the trees and the MLP alike; 632 (4.0%) have an average rank in the safest quarter. A specialist trained only on the safe band reaches AUC 0.577. Taken together there is no evidence of a learnable pattern left in these tables.

External check: Kaggle scored the same recipe at 0.7946 public and 0.7903 private, slightly above our local CV (0.7874) and sealed score (0.7882). So the local numbers were not inflated; if anything they were conservative (a model fitted on 56 percent more rows, and a different test split, both help). The 2018 winners scored 0.8057 private. Only one submission was made, so there is no pick-the-best-of-many effect in this number.

Record-level stacking (previous loans, bureau, POS, instalments, cards scored per record, aggregated per applicant, out of fold) was the one change that helped clearly: +0.0032 CV over the same model, and +0.0044 on the sealed set (0.7882 -> 0.7926). Neighbour target means, shallower trees, slower learning rates, DART, life-event features, a neural network and blends each added nothing or less than +0.0005.

Reading: the new features gave about +0.001, the low-colsample LightGBM +0.0025, DART and blending nothing. CV and sealed agree (gap -0.0007), so the number is believable. Distance to the target: 0.062.

## Protocol

1. **Splits.** `dev` (196,806 rows) for all fitting and choices; `sealed` (49,202 rows, fresh stratified draw) untouched until a milestone; the old holdout is burned. Files and their hash: `v2-protocol/dev_ids.csv`, `sealed_ids.csv` on the lab machine.
2. **Choices by 5-fold CV on dev only**: features, hyperparameters, early stopping (inside the training fold), blend weights, the final recipe.
3. **Target-derived features** (target encodings, neighbour target means, group default rates) are computed **out-of-fold inside each training fold**; validation and sealed rows never contribute (`oof_target_encode`).
4. **Aggregates over the history tables** use only rows that belong to the applicant's own application time or earlier (see the checklist).
5. **Sealed scoring** goes through `score_sealed`: one look per named milestone, appended to `sealed_log.jsonl` with the commit, the feature hash and the CV score. The log is the audit trail of how many looks were taken.
6. **Reporting.** Every result states: CV AUC (mean and spread over folds), sealed AUC and look number, the gap between them, features count and the hash.

## Leakage checklist (run before believing any gain above +0.005)

- [ ] Is every target-based feature computed out-of-fold and inside the training fold?
- [ ] Do history aggregates include rows dated after the application (`DAYS_*` positive, `MONTHS_BALANCE` after 0, or `DAYS_*` beyond the application)?
- [ ] Is anything fit on dev + sealed together (scalers, imputers, PCA, feature selection, `SK_ID_CURR` order)?
- [ ] Does `SK_ID_CURR` or a row-order feature enter the model?
- [ ] Does the gap `CV - sealed` stay below 0.005? A larger gap means the CV is being fitted too.
- [ ] Does a permutation of the target on the training fold give AUC near 0.5 through the same pipeline?

## Experiment queue (from published solutions and our own results)

Each item is tried on CV; kept only if it improves OOF AUC by more than the fold-to-fold noise.

1. **Strong tuned GBDT base**: LightGBM with low `colsample_bytree` (0.1 to 0.3), `cat_smooth`, DART, larger `lambda`; the 2nd-place team reported +0.0010 CV from these alone.
2. **EXT_SOURCE work**: out-of-fold imputation of the three scores with a model, pairwise products and ratios, target mean of the 500 nearest neighbours on (`EXT_SOURCE_1/2/3`, credit/annuity), strictly out-of-fold.
3. **Interest-rate and term features** from previous applications (principal, instalment, term) and an estimate for the current loan.
4. **Time-decayed aggregates** of instalments, POS and card histories (weighted moving averages over the last 3, 6, 12, 24 months), since the recent past carries more signal than the lifetime mean.
5. **Neural network** with RankGauss inputs and embeddings, 5-fold x several seeds; then LightGBM on the NN residuals (the 2nd-place recipe).
6. **Blending**: weights by Nelder-Mead on OOF predictions; seed averaging.
7. **Foundation model**: TabPFN fine-tuned on the same dev folds (already tried by the previous session, not yet competitive at full size).
8. **Fairness and protected attribute**: every model above is also run on the `v2-no-gender` set, to fill the technical report's results table.

## Stop conditions

- Sealed AUC >= 0.85 with the checklist clean: report it, with the recipe and the logs.
- Otherwise, after the queue is exhausted: report the best sealed AUC, the gap to 0.85, what each family of ideas contributed, and why the remaining gap is not closeable with this data.
