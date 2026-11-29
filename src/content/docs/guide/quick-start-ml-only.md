---
title: Quick start (ML only)
description: Current project guide for quick start (ml only).
---

This path trains and evaluates a model without Kubernetes. Obtain the Home Credit CSV files separately; they are not stored in this repository. Use Python 3.10 or newer and install the project requirements.

```bash
pip install -r requirements.txt
# Place the Kaggle CSV files in data/ first.
jupyter notebook notebook/08_prepare_data.ipynb
python services/model-lifecycle/training/train_register.py \
  --data data/complete_feature_dataset.csv \
  --experiment credit-risk --register-name credit_risk_model
jupyter notebook notebook/model_evaluation.ipynb
```

The preparation notebook builds `data/complete_feature_dataset.csv`. Model registration records the run and artifact; the evaluation notebook is the next step for inspecting model metrics. This quick start does not deploy the online serving stack.

## Related pages

- [Data definition](/credit-risk-ml-system/ml/data-definition/)
- [Modeling references](/credit-risk-ml-system/ml/modeling-references/)
- [Notebook guide](/credit-risk-ml-system/guide/notebooks/)
