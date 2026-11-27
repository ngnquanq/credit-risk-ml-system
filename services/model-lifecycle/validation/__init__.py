"""Model validation and stability building blocks shared by training, the promoter and the monitoring job.

* ``bins``       equal-population score bins and per-input bins (the baseline that PSI and CSI compare against)
* ``stability``  PSI / CSI arithmetic and the stable / investigate / shift status
* ``metrics``    AUC, Gini, KS, Brier and the calibration table (numpy and pandas only)
* ``report``     the per-run ``validation.json`` and the MLflow metric names derived from it
* ``gate``       the champion gate (pure Python, standard library only)

Nothing here imports a service, MLflow or XGBoost, so each module loads in the promoter and monitoring images.
"""
