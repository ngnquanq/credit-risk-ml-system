# Guided lab: Follow one credit decision

By the end of the lab, you can explain how one application becomes one recorded automated decision and identify where to look when evidence is missing.

## Read-only walkthrough

1. Open the [runtime sequences](../architecture/c4/docs/04-runtime-sequences.md). Identify the system that first persists the application, the component that emits the feature-ready event, and the component that records the recommendation.
2. Read the intake and serving rows in the [current release evidence](../03-handoff/current-state.md). Record which checks exercised the whole decision path and which checks exercised inference using golden rows.
3. Use the [codebase guide](../architecture/codebase-guide.md) to find the portal, feature processing and model-serving entry points. Follow the decision recorder from its Kafka consumer into the application's persistence layer. Identify the source used by the reporting pipeline.

## Run it in a disposable lab

The hands-on path requires an operational Minikube test environment, its documented prerequisites, test credentials, and the Flink jobs submitted per the [test environment runbook](../03-handoff/test-env-runbook.md). Use synthetic application data. Follow the runbook's MinIO upload-forward instructions when the signed upload URL is cluster-internal.

From the repository root, check the environment and run the smoke.

```sh
make test-env-status TARGET=eks-oss ENV=test
make test-env-e2e TARGET=eks-oss ENV=test
```

Record the result summary and model versions. Check for exactly one recorded automated decision per submission, one readiness event per submission, and zero new enrichment dead letters. Share only aggregate results and synthetic identifiers.

## Self-check

| Question | Expected reasoning |
| --- | --- |
| Triton returned a probability. Has the application decision been recorded? | Confirm persistence through the decision recorder or smoke evidence. Inference alone only establishes that a model returned a score. |
| Did two score versions create two applicant decisions? | The challenger result is shadow evidence. Look for a single recorded automated decision for the submitted application. |
| BI still shows yesterday's counts after a passing smoke. Where do you look? | Check Airflow publication, the relevant reporting mart and its freshness. BI follows the transactional path asynchronously. |
| What does a passing synthetic smoke tell you about portfolio loss? | It verifies the tested path. Portfolio loss requires linked outcomes and mature cohorts. |

Continue with [model validation in the learning path](README.md).
