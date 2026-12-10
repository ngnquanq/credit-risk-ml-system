# What the earlier session (Codex) taught us

Source: its notebook `09_credit_risk_experiment.ipynb` and the `*_results.json` files in this folder. All numbers are ROC AUC on the **earlier holdout** (now burned) unless marked validation. Read them as a ranking of ideas, not as final scores.

## What moved the score

| Step | AUC | Change |
|---|---|---|
| Logistic regression on the application only | 0.7463 | |
| XGBoost on the application only | 0.7594 | +0.013 |
| + history aggregates (previous loans, bureau, instalments, POS, cards) | 0.7724 (validation) | +0.013 |
| + time windows (last 90 days to 2 years) | 0.7764 (validation) | +0.004 |
| + repayment behaviour and peer ratios | 0.7840 (validation) | +0.008 |
| Fold ensemble, three models | 0.7890 | +0.005 |

The external scores carry the most signal: removing `EXT_SOURCE_*` costs 0.060 AUC. The history tables were worth about +0.025 in total, and the gains per idea get smaller each step.

## What did not help (do not repeat)

- **TabPFN** (zero-shot 0.72, fine-tuned 0.74, fine-tuned on full train 0.72): clearly behind boosted trees on 300k rows.
- **CatBoost** as a replacement (0.780 vs 0.784).
- **Group default-rate encodings** (12 extra features): 0.78832 -> 0.78808.
- **Debt-to-income and recent-vs-established change features**: 0.7831 against a 0.7841 baseline.
- **Loan-level repayment sequences**: 0.7839 against 0.7841.
- **Splitting first-time and returning customers into separate models**: no gain over one model.

## What was done right (keep)

- History rows are restricted to events before the application (`DAYS_* < 0`).
- Target encodings are out of fold (`TargetEncoder(cv=5)`); peer statistics use train rows only.
- `CODE_GENDER` is dropped before any model: every result above is already a "no gender" result, which feeds the technical report.

## What was risky (fixed in `protocol.py`)

- The holdout was scored after almost every change and the best configuration kept, so 0.789 is optimistic.
- Early stopping used the validation split that was also used to compare models.
- Blends were plain averages.

## Ideas from published solutions, not yet tried when the session ended

Interest-rate and term proxies from previous applications, time-decayed aggregates, EXT_SOURCE interactions and neighbour target means, low `colsample_bytree` LightGBM, a neural network with RankGauss inputs, and weighted blends. They are in `GOAL.md` and in `build_matrix.py` (the label-free ones).


## Reproducibility of the top teams (checked 2026-11-23)

- Nobody states an exact reproduction. The 17th-place solo repository is "a simplified version" with three single models and no run time; the 2nd-place team's repository documents feature groups but gives no CV or blending recipe; the 1st-place write-up could not be read.
- A single top-20 LightGBM reached 0.7998 private (CV 0.802) with thousands of features, shallow trees, colsample about 0.3 and per-record models for previous loans and bureau credits. The best result of anyone was 0.8057 private. No page reports anything near 0.85.
- What we could reproduce from those write-ups: record-level stacking (+0.003, as reported). What we could not: neighbour target means, shallow-tree tuning, genetic-programming features (the 17th-place author reports they overfit).
