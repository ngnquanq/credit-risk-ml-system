# EKS OSS emulator acceptance run

On 30 November 2026, the single-node Minikube lab ran the `eks-oss` test target. PostgreSQL, Kafka, Redis, Flink and the model-serving workloads ran in Kubernetes. The AWS emulator provided S3, KMS and Secrets Manager. The test application was synthetic.

| Field | Observation |
| --- | --- |
| Application | `HS-560843D8` (`560843d8-ee0e-4b51-a3da-b8908b9e95a7`) |
| Portal result | `Hồ sơ đã được duyệt` |
| Model | Triton `credit_risk:1`, loaded from emulator S3 |
| Decision | `approved`, band `APPROVE`, one status row |
| Time to recorded decision | 187.15 seconds from the application insert, including manual recovery |
| Ready event to recorded decision | About 1.52 seconds |

## Request timeline

All times are UTC. Application, Kafka and cluster evidence came from the same lab run.

| Time | Component | Observed evidence |
| --- | --- | --- |
| 03:32:49 | Applicant portal, Loan API and emulator S3 | Keycloak browser login succeeded. The two synthetic PNG uploads returned HTTP 204 on the API-issued presigned POSTs. The local browser bridge forwarded the multipart body and removed `Origin` and `Referer`. Native browser CORS still needs a direct check. |
| 03:32:49.661 | Audit store | Event 87 recorded `submit_application` as `allowed`. |
| 03:32:49.673 | PostgreSQL | The application row was created. |
| 03:32:49.714 | Loan API | The submit request returned HTTP 201. The HTTP log trace ID was `b1ac5375582f7861db7b857f1f31d9e7`. |
| 03:32:50.675–03:32:51.159 | CDC and enrichment | The bureau consumer queried and returned zero synthetic matches. The DWH consumer queried its three marts and returned no matching rows. Both consumers logged correlation ID `fb18796e58554cfb6cea3111debc0cb3`. |
| 03:32:50–03:32:52 | Flink and Kafka | The three inputs were found in partition 2 at offsets `hc.application_features:91100`, `hc.application_dwh:91736` and `hc.application_ext:205065`. |
| 03:32:50–03:32:52 | Feast | All three inputs reached Feast. Its writes failed with `S3 bucket feast-registry for the Feast registry can't be accessed`. No matching readiness event or decision was present at that point. |
| 03:35:13–03:35:55 | Feast recovery | After AWS credentials synchronized and replicas restarted, only this application's original feature messages were replayed. The DWH message needed a second replay after the old consumer exited. |
| 03:35:55.308 | Feast and Redis | Feast logged publication of one `feature_ready` event when all three groups were complete. |
| 03:35:56.826 | Knative, Triton and decision recorder | The recorder consumed `hc.scoring` partition 2, offset 91609, and logged `INSERTED`. PostgreSQL recorded the approved result with model version 1. The Prometheus metrics showed one `decided` request and one successful inference for `credit_risk:1`. |
| 03:37:54 | Applicant portal | The signed-in applicant saw the approved result. |
| 03:38:25.747 | Audit verifier | The verifier job completed after the decision and emitted `audit.chain.verified` and `audit_chain_ok 1`. |

## Observability coverage

- **Audit.** The application trace contained one allowed `submit_application` and 32 allowed `read_decision` calls during portal polling and reloads. The audited rows had no persisted trace ID. The scoring insertion was corroborated by the decision status table, recorder logs and Kafka offset. Staff Auditor and Underwriter login attempts with the available test credentials were rejected, so the corresponding portal views were not verified in this run. The applicant result rendered, and its support link returned HTTP 404.
- **Tracing.** Jaeger served the query UI and listed `api-service` and `jaeger-all-in-one`. Direct Jaeger lookups for the two request-specific IDs above returned no span data. This run establishes cross-stage correlation through application IDs, structured logs, offsets and the status row. Four of 33 HTTP request trace IDs for this application resolved to three-span Loan API traces, including [this decision read](http://localhost:19686/trace/0b0333fade50fd500a480173b9eca663). A single Jaeger trace from submit through scoring and persistence remains an open acceptance item.
- **Logging.** A Filebeat index search returned 114 matching documents, including Loan API, enrichment, Feast, scoring and recorder logs. The query matched the public application ID or its internal correlation key after submission.
- **Monitoring.** Node, Kubernetes, Kafka exporter, scoring and Triton scrape targets were up. The three Feast groups, `knative-scoring-consumer` and `decision-recorder` had zero reported lag at the post-run snapshot. The single node needed scheduling headroom for Elasticsearch and the new scoring revision. Idle scoring revisions were scaled down and the temporarily paused auxiliary workloads were scaled back up.

## Lab access during the run

- [Grafana](http://localhost:19300/)
- [Prometheus](http://localhost:19090/graph)
- [Jaeger](http://localhost:19686/)
- [Kibana](http://localhost:19561/)

The applicant URL uses the `apply.credit.local` host mapping in the prepared browser. The local observability links depend on the SSH forwards to the lab.
