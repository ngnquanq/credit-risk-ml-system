# Vendored dependencies used by the lab

Use `make k8s-kubeflow-lab` for standalone Kubeflow Pipelines after the internal CA is ready. The legacy `k8s-kubeflow` target starts by applying cluster-scoped resources and later fails on the absent `env/dev` and `env/platform-agnostic` directories. The repository ignores directories named `env/`. Treat the legacy target as unsupported. The lab overlay provides an API for trial runs and omits the UI, visualization server, viewer controller, cache server, multi-user support and Istio. Submit API runs with caching disabled.

## Source versions and local changes

| Dependency | Checked-in version and source | Local deployment changes |
|---|---|---|
| Kubeflow Pipelines | Kubeflow Pipelines 2.14.3 base, as recorded by its image tags and install ConfigMap under [manifests](ml/kubeflow/manifests/kustomize) | The [lab overlay](ml/kubeflow/lab/kustomization.yaml) pins API server, driver and launcher to 2.18.3, uses PostgreSQL 15 and internal MinIO, adds PostgreSQL TLS via the internal CA, and adjusts optional components, resources and rollout strategy. |
| Knative | Knative Serving 1.13.1, Kourier 1.13.0, Eventing 1.13.7 and Kafka components 1.13.6. Versioned upstream manifests are under [vendor](ml/knative/vendor). | Make targets configure Kourier and substitute the target Kafka broker address. The scoring path uses the Knative Service, KafkaSource, Sequence and KafkaSinks. |
| KServe | KServe CRD and controller charts v0.15.0 under [kserve](ml/kserve) | The Makefile enables the Knative addressable resolver and manages installation of serving runtimes. |
| KubeRay | KubeRay operator chart 1.4.2 under [kuberay-operator](ml/kuberay-operator) | The install uses the checked-in values and the repository's RayCluster manifest. |
| MLflow and MinIO | MLflow chart 1.6.3 with application 3.4.0, and Bitnami MinIO chart 17.0.21 for registry, training and serving storage | `values.internal.yaml` files and the training `minio.values.yaml` keep storage endpoints internal. The Makefile supplies runtime credentials and artifact-store settings. |
| Monitoring | Prometheus Community kube-prometheus-stack chart 45.7.1, Prometheus Operator v0.63.0, with bundled dependencies under [charts](foundation/observability/monitoring/kube-prometheus-stack/charts) | `values.custom.yaml` configures storage, scrape and rule selection, and resource settings. Platform monitors, dashboards and rules are maintained beside the chart. |
| Logging and tracing | Elastic ECK operator chart 3.2.0, Elastic ECK stack 0.17.0, and Jaeger chart 3.4.1 with app version 1.53.0 | Logging uses `eck-values.custom.yaml`. Tracing uses `values.custom.yaml` and a separate OTLP service. |

## Update procedure

1. Choose a specific upstream release. Obtain its release manifest tree or chart package and locked dependencies from the upstream project. Verify the release metadata and record the release, source artifact and checksum with the update.
2. Replace the vendored source files with the selected version. Review upstream changes separately from the local overlays and values. Preserve intentional local changes, including KFP PostgreSQL TLS, the pinned 2.18.3 lab components until deliberately revised, and the monitoring CRDs used by core workloads.
3. Render the affected Kustomize overlays and Helm charts using the same values as the Make targets. Verify that KFP still renders from the checkout and that its API, driver, launcher, PostgreSQL and Argo workflow controller versions work together. Review changed CRDs, images and permissions.
4. Check the rendered lab overlay and its local overrides in the update review. The first-party manifest staging step in the security workflow excludes the vendored trees, including the KFP directory. On a disposable profile, verify the supported install, wait for rollouts and run one API-submitted KFP trial before updating the documented versions.
