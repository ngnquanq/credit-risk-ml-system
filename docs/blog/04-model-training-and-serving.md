# Why each model ships with its own feature contract

Retraining can change the number, order and interpretation of model inputs. A serving service that relies on a global list of columns can pair a new model with old preprocessing, or an old model with newly changed features. We package model versions with their ordered inputs, preprocessing and integrity metadata so scoring can load the contract that belongs to the routed version.

Training registers artifacts and metrics in MLflow. The promoter assembles the serving bundle and Triton artifacts. Scoring resolves inputs against Feast and selects an explicit Triton version. The challenger can run alongside the champion with its own bundle. Its result supplies comparison evidence, while the champion path owns the automated recommendation.

## Test the artifact, then test the decision to promote

Use golden records to compare the exported model with the served version. Independently test online feature coverage since a matching prediction on prepared inputs says little about the availability of those inputs during a real application. In the lab, both routed versions scored 25 golden rows in live Triton. Both also scored one live Feast profile with 9 of 23 inputs populated.

A candidate can serve correctly and still fail the quality gate. The stored challenger AUC of 0.68547 is below the 0.72 promotion floor. A defensible promotion assessment still requires comparable performance and fairness on an independent shared holdout, plus signed approval and rollback evidence.

[Training implementation](../../services/model-lifecycle/training) · [Promoter](../../services/model-lifecycle/promoter) · [Serving architecture](../architecture/model-serving.md) · [Release evidence](../03-handoff/current-state.md)
