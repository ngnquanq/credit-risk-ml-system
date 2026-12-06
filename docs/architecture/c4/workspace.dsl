/*
 * Credit Risk Decisioning Platform — C4 model (Structurizr DSL).
 *
 * Source of truth for the architecture diagrams in docs/architecture/.
 * Models the current lab runtime and the two production deployment targets.
 *
 * View locally:  docker run -it --rm -p 8081:8080 -v "$PWD/docs/architecture/c4:/usr/local/structurizr" structurizr/structurizr local
 * Validate:      docker run --rm -v "$PWD/docs/architecture/c4:/usr/local/structurizr" structurizr/structurizr validate -w /usr/local/structurizr/workspace.dsl
 * Export:        see docs/architecture/c4/README.md
 *
 * Deployment verification status is stated in each deployment view; see
 * docs/architecture/environments.md and ADR-0020/ADR-0021.
 */
workspace "Credit Risk Decisioning Platform" "Event-driven loan scoring: CDC -> stream features -> Feast/Redis -> KServe, on Minikube." {

    !identifiers hierarchical

    model {
        properties {
            "structurizr.groupSeparator" "/"
        }

        # ------------------------------------------------------------------
        # People
        # ------------------------------------------------------------------
        applicant = person "Loan applicant" "Registers, applies and follows the result in the applicant portal"
        loanOfficer = person "Loan officer" "Enters walk-in applications at a branch"
        underwriter = person "Underwriter" "Reviews applications routed for manual review"
        riskManager = person "Credit risk manager" "Owns the decision policy"
        auditor = person "Auditor" "Traces decisions, read-only"
        scientist = person "Data scientist" "Trains and promotes models"
        engineer = person "Platform engineer" "Deploys and operates the platform"

        # ------------------------------------------------------------------
        # External software systems
        # ------------------------------------------------------------------
        kaggle = softwareSystem "Home Credit Default Risk dataset" "Stands in for bureau and history data" "External"
        registries = softwareSystem "Public container registries" "Public container images" "External"
        github = softwareSystem "GitHub" "Source code and model builds" "External"

        # ------------------------------------------------------------------
        # The system
        # ------------------------------------------------------------------
        crs = softwareSystem "Credit Risk Decisioning Platform" "Captures applications, computes risk decisions and records outcomes" {
            !docs docs

            # ============ Intake plane ============
            group "1 Intake (ns: api-gateway)" {
                ingress = container "Ingress controller" "Routes web and API traffic" "ingress-nginx" "Infra"

                frontend = container "Legacy Streamlit UI" "Retired entry point; retained only for historical deployment context" "Python, Streamlit :8501" "Web,Unused" {
                    properties {
                        "source" "application/frontend/frontend.py, utils.py"
                        "k8s" "Deployment frontend-service, ns api-gateway"
                    }
                }

                api = container "Loan Application API" "Accepts applications, issues upload URLs" "Python, FastAPI" {
                    properties {
                        "source" "services/loan-api/src/entrypoints/api, workflows, domain, infrastructure, core"
                        "k8s" "Deployment api-service x2, ns api-gateway, image ngnquanq/credit-risk-api:latest"
                    }
                    routes = component "HTTP routes" "HTTP endpoints" "FastAPI"
                    deps = component "Dependency wiring" "Wires dependencies per request" "FastAPI" "Risk"
                    workflow = component "SubmitLoanWorkflow" "Submit-application use case" "Python"
                    domain = component "Domain model and ports" "Entities and ports" "Python (domain/)"
                    repo = component "PostgresLoanRepository" "Saves applications" "SQLAlchemy"
                    docAdapter = component "Document storage adapter" "Issues upload URLs" "MinIO client"
                    persistenceModels = component "Persistence models and session" "Tables and schemas" "SQLAlchemy, Pydantic"
                    apiTracing = component "Tracing setup" "Tracing" "OpenTelemetry"
                    apiKeyGuard = component "API key guard" "API key check for load-test clients" "FastAPI Depends"
                    authn = component "Token verification" "Verifies Keycloak bearer tokens" "FastAPI"
                    authz = component "Authorization policy" "Applies the access policy to each request" "Python"
                    auditWriter = component "Audit writer" "Appends access and decision audit events" "Python"
                    reviewRoutes = component "Review, policy and audit routes" "Review and audit endpoints" "FastAPI router"
                }
            }

            # ============ Operational data plane ============
            group "2 Operational data (ns: data-services)" {
                opsDb = container "Operational database" "Stores applications and statuses" "PostgreSQL 15" "Database"
                pgbouncer = container "Connection pooler" "Pools database connections" "PgBouncer" "Infra"
                docStore = container "Document object store" "Stores uploaded documents" "MinIO (data-minio-server)" "Storage"
                debezium = container "CDC connector" "Streams database changes to Kafka" "Kafka Connect, Debezium" "Infra"
                kafka = container "Event broker" "Event backbone" "Apache Kafka" "Infra"
                schemaRegistry = container "Schema registry" "Deployed, unused" "Confluent" "Infra,Unused"
                kafkaUi = container "Kafka UI" "Topic browser for engineers" "provectuslabs/kafka-ui" "Tool"

                group "Kafka topics (4 partitions, RF 1)" {
                    tCdc = container "hc.applications.public.loan_applications" "Application change events" "Kafka topic, JSON" "Topic"
                    tAppFeatures = container "hc.application_features" "Applicant features" "Kafka topic, upsert JSON" "Topic"
                    tExtRaw = container "hc.application_ext_raw" "Raw bureau data" "Kafka topic, JSON" "Topic"
                    tExt = container "hc.application_ext" "Bureau features" "Kafka topic, upsert JSON" "Topic"
                    tDwh = container "hc.application_dwh" "Internal-history features" "Kafka topic, JSON" "Topic"
                    tReady = container "hc.feature_ready" "All features ready" "Kafka topic, JSON" "Topic"
                    tScoring = container "hc.scoring" "Decisions and scores" "Kafka topic" "Topic"
                    tDlq = container "hc.scoring.dlq" "Failed scoring events" "Kafka topic, JSON" "Topic"
                    tTimeout = container "hc.feature_timeout" "Hard-deadline events for applications with incomplete feature groups" "Kafka topic, JSON" "Topic"
                }
            }

            # ============ Stream feature engineering ============
            group "3 Stream feature engineering (ns: data-services)" {
                flink = container "Stream processing cluster" "Derives and aggregates features" "Apache Flink, PyFlink" "Risk" {
                    properties {
                        "source" "services/stream-features/flink/jobs"
                    }
                    cdcJob = component "CDC application ETL job" "Derives applicant features" "Flink SQL" "Risk"
                    cdcUdfs = component "CDC UDFs" "Feature helpers" "PyFlink UDFs" "Risk"
                    bureauJob = component "Bureau aggregation job" "Aggregates bureau history" "Flink SQL"
                    bureauUdfs = component "Bureau aggregation UDF" "Aggregation helper" "PyFlink UDF" "Risk"
                }

                bureauConsumer = container "External bureau service" "Fetches bureau history" "Python, Kafka" {
                    properties {
                        "source" "services/loan-api/src/entrypoints/bureau_consumer.py, infrastructure/external/bureau_client.py"
                        "k8s" "Deployment bureau-consumer, HPA 2-6 @70% CPU (topic has 4 partitions)"
                    }
                    bLoop = component "Batch consume loop" "Batch consume loop" "Python" "Risk"
                    bExtract = component "CDC id extractor" "Reads the applicant id" "Python"
                    bClient = component "Bureau client" "Queries bureau data" "clickhouse-connect"
                    bProducer = component "Raw producer" "Publishes raw rows" "confluent-kafka Producer"
                }

                dwhConsumer = container "DWH features service" "Looks up internal history" "Python, Kafka" {
                    properties {
                        "source" "services/loan-api/src/entrypoints/feature_consumer.py, infrastructure/external/dwh_client_ch.py"
                        "k8s" "Deployment feature-consumer, HPA 2-6 @70% CPU (topic has 4 partitions)"
                    }
                    dLoop = component "Batch consume loop" "Batch consume loop" "DWHFeaturesService.run()" "Risk"
                    dExtract = component "CDC id extractor" "Reads the applicant id" "Python"
                    dClient = component "DWH client" "Queries the marts" "clickhouse-connect"
                    dFlatten = component "Schema-driven flattener" "Flattens rows to features" "process_loan_application()"
                }
            }

            # ============ Warehouse ============
            group "4 Warehouse (ns: data-services)" {
                chExternal = container "Bureau store (simulated credit bureau)" "Bureau data" "ClickHouse" "Database,Risk"
                chDwh = container "Raw internal history" "Raw internal history" "ClickHouse" "Database"
                chMart = container "Feature marts" "Feature tables" "ClickHouse" "Database"
                chLoader = container "Warehouse loader" "Loads source files" "K8s Jobs" "Job"
                dbt = container "Feature mart transformations" "Builds the feature tables" "dbt" "Job" {
                    stg = component "Staging models" "Cleans source tables" "dbt SQL (models/staging)"
                    marts = component "Mart models" "Customer-level aggregates" "dbt SQL (models/mart)"
                }
            }

            # ============ Feature platform ============
            group "5 Feature platform (ns: feature-registry)" {
                feastApply = container "Feature registration job" "Registers feature definitions" "K8s Job, Feast" "Job"
                feastStream = container "Feast stream materialiser" "Writes features, detects completeness" "Python, Feast" {
                    properties {
                        "source" "services/feature-store/feast_repo/stream_processor.py, redis_coordination.lua"
                        "k8s" "Deployment feast-stream, HPA 2-6, ns feature-registry"
                    }
                    fConsumers = component "Topic consumer threads" "Read the feature topics" "kafka-python" "Risk"
                    fBuffers = component "Micro-batch buffers and flushers" "Micro-batch writes" "Python threads" "Risk"
                    fWriter = component "Online store writer" "Writes to the online store" "Feast SDK"
                    fCoord = component "Completeness coordinator" "Tracks which groups arrived" "Redis Lua script"
                    fReady = component "Readiness publisher" "Announces readiness" "kafka-python Producer" "Risk"
                readiness = component "Readiness coordinator" "Uses Redis Lua to publish readiness once and emit hard-timeout events for incomplete groups" "Python module + Redis Lua"
                }
                redis = container "Online store" "Online feature store" "Redis 7 (alpine)" "Database"
            }

            # ============ Scoring / serving ============
            group "6 Scoring (ns: kserve, knative-eventing, model-serving)" {
                kafkaSource = container "Feature-ready event source" "Turns ready events into requests" "Knative Eventing" "Eventing"
                sequence = container "Scoring sequence" "Runs scoring, delivers the result" "Knative Flows" "Eventing,Risk"
                outputSink = container "Scoring output sink" "Writes decisions to Kafka" "Knative KafkaSink" "Eventing"
                dlqSink = container "Scoring dead-letter sink" "Writes failures to Kafka" "Knative KafkaSink" "Eventing"

                scoring = container "Credit risk scoring service" "Fetches features and applies decision policy" "Python, FastAPI" {
                    properties {
                        "source" "services/scoring"
                        "k8s" "Knative scoring service in kserve"
                    }
                    sRoutes = component "Scoring endpoints" "Receives scoring requests and returns CloudEvents" "FastAPI"
                    sLoader = component "Model loader" "Loads the model" "Python" "Risk"
                    sFeast = component "Feature fetcher" "Fetches features" "Feast SDK" "Risk"
                    sMapper = component "Feature mapper" "Maps features to inputs" "Python"
                    sPredict = component "Predictor" "Requests versioned inference" "Triton client"
                    sEvent = component "CloudEvent responder" "Wraps the result" "_cloudevent_response()"
                    sTiming = component "Timing and tracing" "Timing and tracing" "loguru + OpenTelemetry"
                sPolicy = component "Decision policy" "Maps a score to a decision band" "Python module"
                sExplainer = component "Explainer" "Maps feature attributions to reason codes" "Python, SHAP"
                }

                triton = container "Triton inference server" "Serves versioned model predictions" "NVIDIA Triton Inference Server"
                servingWatcher = container "Model promoter" "Validates model promotion and reconciles the active Triton model route" "Python, Kubernetes API" "Controller" {
                    registry = component "Registry reader" "Reads desired aliases and metadata" "MLflow client"
                    reconcile = component "Promotion reconciler" "Validates artifacts and tests serving" "Python"
                    publish = component "Routing writer" "Activates validated model versions" "Kubernetes API"
                }
                routingConfig = container "Scoring routing configuration" "Champion, challenger and previous model versions; promoter writes after validation, scoring reads" "Kubernetes ConfigMap" "Configuration"
                imageRegistry = container "In-cluster image registry" "Holds serving images" "Docker registry" "Infra"
                servingStore = container "Serving object store" "Holds model bundles and registry" "MinIO" "Storage"
            }

            # ============ Model lifecycle ============
            group "7 Model lifecycle (ns: model-registry, training-data, kubeflow, ray)" {
                workstationTraining = container "Local training toolkit" "Local training and tuning" "Python, Jupyter" "Workstation"
                trainingStore = container "Training snapshot store" "Holds training snapshots" "MinIO" "Storage"
                kfp = container "Training pipeline" "Runs training pipelines" "Kubeflow Pipelines" {
                    kFetch = component "fetch_minio_snapshot" "Fetches the snapshot" "KFP component"
                    kRay = component "ray_tune_hyperparams" "Tunes hyperparameters" "KFP component"
                    kTrain = component "train_and_register" "Trains and registers" "KFP component" "Risk"
                }
                ray = container "Distributed tuning cluster" "Distributed tuning" "Ray 2.31 on KubeRay" "Compute"
                mlflow = container "Experiment tracking and model registry" "Tracks experiments, registers models" "MLflow"
                mlflowDb = container "Registry backend store" "Registry database" "PostgreSQL" "Database"
                mlflowArtifacts = container "Model artifact store" "Model files" "MinIO (ns model-registry)" "Storage"
                mlflowWatcher = container "Promotion watcher" "Starts a build on promotion" "Python" "Controller"
                bentoBuilder = container "Bento builder job" "Builds a serving bundle" "K8s Job, BentoML" "Job,Risk"
            }

            # ============ Current decision, identity and audit runtime ============
            group "10 Decision delivery (ns: api-gateway)" {
                decisionRecorder = container "Decision recorder" "Records each decision and status" "Python, Kafka" {
                    consume = component "Kafka consumer" "Reads scoring, timeout and failure events" "Python"
                    dispatch = component "Decision handlers" "Map events to decision or referral" "Python"
                    persist = component "Status writer" "Persists idempotent outcomes" "PostgreSQL"
                }
            }
            group "11 Shared libraries (planned)" {
                featureCatalog = container "Feature catalog" "Defines features and model inputs" "Python, JSON + YAML" "Library,Planned"
                trainingRecipe = container "Training recipe" "One way to train and register" "Python package" "Library,Planned"
            }

            group "12 Identity and portals (ns: identity, portals)" {
                staffIngress = container "Staff ingress" "Internal entry for staff" "ingress-nginx" "Infra"
                keycloak = container "Identity provider" "OIDC sign-in for staff and applicants" "Keycloak, OIDC"
                sessionRedis = container "Portal session store" "Stores server-side OIDC sessions" "Redis" "Database"
                keycloakDb = container "Identity database" "Stores identity and sessions" "PostgreSQL" "Database"
                staffPortal = container "Staff portal" "Staff application intake and manual-review workflow" "TypeScript, Next.js" "Web" {
                    auth = component "OIDC routes" "Signs users in and processes callbacks" "Next.js + openid-client"
                    sessions = component "Session adapter" "Reads and refreshes server-side sessions" "Redis client"
                    review = component "Review actions" "Submits staff actions to the API" "Next.js server actions"
                }
                applicantPortal = container "Applicant portal" "Self-service application and decision status" "TypeScript, Next.js" "Web" {
                    auth = component "OIDC routes" "Signs users in and processes callbacks" "Next.js + openid-client"
                    sessions = component "Session adapter" "Reads and refreshes server-side sessions" "Redis client"
                    intake = component "Application actions" "Submits and reads applications" "Next.js server actions"
                }
            }
            group "Reporting and orchestration" {
                airflow = container "Workflow scheduler" "Runs reporting and retraining orchestration" "Apache Airflow" {
                    sync = component "Source sync" "Copies decision and status inputs" "Airflow task"
                    publish = component "Mart publisher" "Builds and validates reporting marts" "Airflow task"
                    retrain = component "Retraining gate" "Checks evidence and submits eligible candidates" "Airflow DAG"
                }
                superset = container "Reporting dashboards" "Queries operational and portfolio views" "Apache Superset"
            }
            group "13 Audit (ns: api-gateway)" {
                auditDb = container "Audit log" "Append-only audit log" "PostgreSQL" "Database"
            }

            # ============ Observability ============
            group "8 Observability (ns: monitoring, logging)" {
                prometheus = container "Metrics" "Metrics" "Prometheus" "Observability"
                grafana = container "Dashboards" "Dashboards" "Grafana" "Observability"
                elastic = container "Log store and search" "Log search" "Elastic Stack" "Observability"
                jaeger = container "Trace collector" "Trace collector" "Jaeger" "Observability,Optional"
            }

            # ============ Test harness ============
            group "9 Test harness" {
                loadTest = container "End-to-end load test harness" "End-to-end load test" "Locust" "Test"
            }
        }

        # ==================================================================
        # Relationships — intake
        # ==================================================================
        applicant -> crs.ingress "Opens the web UI" "HTTP :80"
        crs.ingress -> crs.frontend "Legacy route (retired)" "HTTP :8501" "Optional"
        crs.ingress -> crs.api.routes "Routes '/api/*' (rewrite)" "HTTP :80 -> :8000"
        crs.frontend -> crs.api.routes "Legacy submit path (retired)" "HTTP/JSON" "Optional"
        crs.frontend -> crs.docStore "Legacy upload path (retired)" "HTTP PUT" "Optional"

        crs.api.routes -> crs.api.deps "Resolves the use case" "FastAPI Depends"
        crs.api.deps -> crs.api.workflow "Constructs with repo + gateway" "In-process call"
        crs.api.deps -> crs.api.repo "Constructs with AsyncSession" "In-process call"
        crs.api.routes -> crs.api.workflow "execute(SubmitLoanInput)" "async call"
        crs.api.workflow -> crs.api.domain "Creates LoanApplication" "In-process call"
        crs.api.workflow -> crs.api.repo "save(application)" "LoanRepository port"
        crs.api.repo -> crs.api.domain "Implements LoanRepository" "In-process call"
        crs.api.repo -> crs.api.persistenceModels "Maps entity <-> ORM rows" "In-process call"
        crs.api.routes -> crs.api.persistenceModels "Reads applications" "In-process call"
        crs.api.routes -> crs.api.docAdapter "presigned-url requests" "In-process call"
        crs.api.routes -> crs.api.apiTracing "Instrumented by" "In-process call"

        crs.api.persistenceModels -> crs.opsDb "INSERT/UPDATE loan_applications" "asyncpg :5432"
        crs.api.docAdapter -> crs.docStore "Ensures bucket exists" "S3 API"
        crs.api.apiTracing -> crs.jaeger "Exports spans" "OTLP gRPC" "Optional"

        # ==================================================================
        # Relationships — CDC and Kafka plumbing
        # ==================================================================
        crs.debezium -> crs.opsDb "Streams table changes" "Logical replication"
        crs.debezium -> crs.tCdc "Publishes change events" "Kafka Connect producer"
        crs.pgbouncer -> crs.opsDb "Pools client sessions" "PostgreSQL :5432"
        crs.kafkaUi -> crs.kafka "Browses topics and consumer groups" "Kafka admin"
        crs.schemaRegistry -> crs.kafka "Stores schemas in _schemas" "Kafka"

        # ==================================================================
        # Relationships — stream feature engineering
        # ==================================================================
        crs.flink.cdcJob -> crs.tCdc "Consumes change events" "Kafka source"
        crs.flink.cdcJob -> crs.flink.cdcUdfs "Calls per row" "In-process call"
        crs.flink.cdcJob -> crs.tAppFeatures "Upserts application feature rows" "upsert-kafka"
        crs.flink.bureauJob -> crs.tExtRaw "Consumes raw bureau payloads" "Kafka source"
        crs.flink.bureauJob -> crs.flink.bureauUdfs "Aggregates per payload" "In-process call"
        crs.flink.bureauJob -> crs.tExt "Upserts bureau feature rows" "upsert-kafka"

        crs.bureauConsumer.bLoop -> crs.tCdc "Consumes change events" "Kafka"
        crs.bureauConsumer.bLoop -> crs.bureauConsumer.bExtract "Extracts sk_id_curr" "In-process call"
        crs.bureauConsumer.bLoop -> crs.bureauConsumer.bClient "Fetches bureau data" "In-process call"
        crs.bureauConsumer.bLoop -> crs.bureauConsumer.bProducer "Produces result + trace headers" "In-process call"
        crs.bureauConsumer.bClient -> crs.chExternal "SELECT bureau" "ClickHouse HTTP :8123"
        crs.bureauConsumer.bProducer -> crs.tExtRaw "Publishes raw bureau payload" "Kafka"
        crs.bureauConsumer.bLoop -> crs.jaeger "Exports spans external_bureau_process" "OTLP gRPC" "Optional"

        crs.dwhConsumer.dLoop -> crs.tCdc "Consumes change events" "Kafka"
        crs.dwhConsumer.dLoop -> crs.dwhConsumer.dExtract "Extracts sk_id_curr" "In-process call"
        crs.dwhConsumer.dLoop -> crs.dwhConsumer.dFlatten "Builds flat record (20 concurrent)" "In-process call"
        crs.dwhConsumer.dFlatten -> crs.dwhConsumer.dClient "fetch_all_by_sk_id_curr" "In-process call"
        crs.dwhConsumer.dClient -> crs.chMart "Reads history by id" "ClickHouse HTTP :8123"
        crs.dwhConsumer.dLoop -> crs.tDwh "Publishes flat mart record" "Kafka"
        crs.dwhConsumer.dLoop -> crs.jaeger "Exports spans dwh_features_process" "OTLP gRPC" "Optional"

        # ==================================================================
        # Relationships — warehouse
        # ==================================================================
        engineer -> crs.chLoader "make k8s-load-dwh" "kubectl"
        crs.chLoader -> kaggle "Reads source files" "File"
        crs.chLoader -> crs.chDwh "Creates tables" "clickhouse-client native"
        crs.chLoader -> crs.chExternal "Creates tables" "clickhouse-client native"
        crs.dbt.stg -> crs.chDwh "Selects raw tables" "dbt-clickhouse"
        crs.dbt.marts -> crs.dbt.stg "ref()" "In-process call"
        crs.dbt.marts -> crs.chExternal "Selects bureau" "dbt-clickhouse"
        crs.dbt.marts -> crs.chMart "CREATE TABLE AS mart_*" "dbt-clickhouse"

        # ==================================================================
        # Relationships — feature platform
        # ==================================================================
        crs.feastApply -> crs.kafka "Infers feature schemas" "kafka-python"
        crs.feastApply -> crs.servingStore "Writes registry.db" "S3 API"
        crs.feastStream.fConsumers -> crs.tAppFeatures "Consumes" "Kafka"
        crs.feastStream.fConsumers -> crs.tExt "Consumes" "Kafka"
        crs.feastStream.fConsumers -> crs.tDwh "Consumes" "Kafka"
        crs.feastStream.fConsumers -> crs.feastStream.fBuffers "Queues" "ThreadPoolExecutor(20)"
        crs.feastStream.fBuffers -> crs.feastStream.fWriter "Flushes batch" "In-process call"
        crs.feastStream.fWriter -> crs.feastStream.fCoord "After each batch write" "In-process call"
        crs.feastStream.fCoord -> crs.feastStream.fReady "count == 3" "In-process call"
        crs.feastStream.fWriter -> crs.redis "write_to_online_store (DB 0)" "Redis protocol"
        crs.feastStream.fWriter -> crs.servingStore "Loads and refreshes registry.db" "S3 API"
        crs.feastStream.fCoord -> crs.redis "Tracks arrived groups" "Redis Lua"
        crs.feastStream.fReady -> crs.tReady "Publishes readiness event" "Kafka"

        # ==================================================================
        # Relationships — scoring
        # ==================================================================
        crs.kafkaSource -> crs.tReady "Consumes" "Kafka"
        crs.kafkaSource -> crs.sequence "Delivers CloudEvent" "HTTP CloudEvents"
        crs.kafkaSource -> crs.dlqSink "Dead-letters undeliverable events" "HTTP CloudEvents"
        crs.staffPortal.auth -> crs.keycloak "Exchanges the staff authorization code" "OIDC"
        crs.applicantPortal.auth -> crs.keycloak "Exchanges the customer authorization code" "OIDC"
        crs.staffPortal.auth -> crs.staffPortal.sessions "Creates the portal session" "TypeScript"
        crs.applicantPortal.auth -> crs.applicantPortal.sessions "Creates the portal session" "TypeScript"
        crs.staffPortal.sessions -> crs.sessionRedis "Stores and reads staff sessions" "Redis"
        crs.applicantPortal.sessions -> crs.sessionRedis "Stores and reads applicant sessions" "Redis"
        crs.staffPortal.review -> crs.staffPortal.sessions "Resolves the staff session" "TypeScript"
        crs.applicantPortal.intake -> crs.applicantPortal.sessions "Resolves the applicant session" "TypeScript"
        crs.staffPortal.review -> crs.api "Sends staff review actions" "HTTP"
        crs.applicantPortal.intake -> crs.api "Submits or reads a case" "HTTP"
        crs.decisionRecorder.consume -> crs.decisionRecorder.dispatch "Dispatches the record" "Python"
        crs.decisionRecorder.dispatch -> crs.decisionRecorder.persist "Records decision or review referral" "Python"
        crs.decisionRecorder.persist -> crs.opsDb "Writes status before offset commit" "SQL"
        crs.servingWatcher.registry -> crs.mlflow "Reads aliases and model metadata" "HTTP"
        crs.servingWatcher.reconcile -> crs.servingWatcher.registry "Resolves desired model" "Python"
        crs.servingWatcher.reconcile -> crs.triton "Checks version readiness and parity" "Triton API"
        crs.servingWatcher.reconcile -> crs.servingWatcher.publish "Activates validated routing" "Python"
        crs.servingWatcher.publish -> crs.routingConfig "Writes active version routing" "Kubernetes API"
        crs.airflow.sync -> crs.opsDb "Reads decision and status history" "SQL"
        crs.airflow.sync -> crs.airflow.publish "Hands off synchronized inputs" "Airflow dependency"
        crs.airflow.publish -> crs.dbt "Runs reporting transformations" "dbt"
        crs.airflow.retrain -> crs.kfp "Submits eligible training candidate" "KFP API"
        crs.superset -> crs.opsDb "Queries operational reporting views" "SQL"
        crs.superset -> crs.chMart "Queries analytical marts" "SQL"
        crs.sequence -> crs.scoring.sRoutes "Requests a score" "HTTP CloudEvents via"
        crs.sequence -> crs.outputSink "Forwards step reply" "HTTP CloudEvents"
        crs.sequence -> crs.dlqSink "Dead-letters failed step deliveries" "HTTP CloudEvents"
        crs.outputSink -> crs.tScoring "Produces decision" "Kafka"
        crs.dlqSink -> crs.tDlq "Produces failed event" "Kafka"

        crs.scoring.sRoutes -> crs.scoring.sLoader "ensure_model_loaded()" "In-process call"
        crs.scoring.sRoutes -> crs.scoring.sFeast "_fetch_features_from_feast" "In-process call"
        crs.scoring.sFeast -> crs.scoring.sMapper "Maps result to model columns" "In-process call"
        crs.scoring.sRoutes -> crs.scoring.sPredict "_predict_and_create_response()" "In-process call"
        crs.scoring.sPredict -> crs.triton "Requests versioned inference" "Triton HTTP v2"
        crs.scoring.sPredict -> crs.scoring.sMapper "Builds the input row" "In-process call"
        crs.scoring.sRoutes -> crs.scoring.sEvent "Wraps result / under-review" "In-process call"
        crs.scoring.sRoutes -> crs.scoring.sTiming "Logs timings" "In-process call"
        crs.scoring.sFeast -> crs.redis "get_online_features (DB 0)" "Redis protocol"
        crs.scoring.sFeast -> crs.servingStore "Loads registry.db (per request)" "S3 API"
        crs.scoring.sLoader -> crs.servingStore "Resolves feature views" "S3 API"
        crs.scoring -> crs.jaeger "Exports inference spans" "OTLP gRPC" "Optional"
        crs.decisionRecorder -> crs.jaeger "Exports processing spans" "OTLP gRPC" "Optional"

        # ==================================================================
        # Relationships — model lifecycle
        # ==================================================================
        scientist -> crs.workstationTraining "Runs notebooks" "Terminal / Jupyter"
        scientist -> crs.mlflow "Compares runs" "MLflow UI / client"
        scientist -> crs.kfp "Uploads and runs the training pipeline" "KFP UI / SDK"
        crs.workstationTraining -> kaggle "Reads training data" "File"
        crs.workstationTraining -> crs.mlflow "Logs and registers the model" "MLflow REST"
        crs.workstationTraining -> crs.mlflowArtifacts "Uploads artifacts" "S3 API"

        engineer -> crs.chMart "make k8s-export-training-snapshot" "kubectl exec"
        crs.chMart -> crs.trainingStore "INSERT INTO FUNCTION s3 CSVWithNames" "ClickHouse s3 table"
        crs.kfp.kFetch -> crs.trainingStore "Downloads snapshot CSV" "S3 API"
        crs.kfp.kFetch -> crs.kfp.kRay "Dataset artifact" "In-process call"
        crs.kfp.kRay -> crs.ray "Submits trials" "Ray client"
        crs.kfp.kRay -> crs.kfp.kTrain "best_params_json" "In-process call"
        crs.kfp.kTrain -> crs.mlflow "Logs run, registers, transitions stage" "MLflow REST"
        crs.kfp.kTrain -> crs.mlflowArtifacts "Uploads model + feast_metadata.yaml" "S3 API"

        crs.mlflow -> crs.mlflowDb "Reads/writes runs and registry" "PostgreSQL"
        crs.mlflow -> crs.mlflowArtifacts "Serves / proxies artifacts" "S3 API"
        crs.mlflowWatcher -> crs.mlflow "Polls Production version every 10 s" "MLflow REST"
        crs.mlflowWatcher -> crs.bentoBuilder "Creates Job with MODEL_URI" "Kubernetes API"
        crs.bentoBuilder -> github "git clone APP_REPO@APP_REF" "HTTPS"
        crs.bentoBuilder -> crs.mlflow "Loads promoted model" "MLflow REST"
        crs.bentoBuilder -> crs.mlflowArtifacts "Downloads model artifacts" "S3 API"
        crs.bentoBuilder -> crs.servingStore "Uploads the bundle" "S3 API"
        crs.servingWatcher -> crs.mlflow "Reads champion and challenger aliases" "MLflow API"
        crs.servingWatcher -> crs.servingStore "Publishes and verifies immutable model bundles" "S3 API"
        crs.servingWatcher -> crs.triton "Loads model versions and checks prediction parity" "Triton HTTP v2"
        crs.servingWatcher -> crs.routingConfig "Writes route only after validation" "Kubernetes API"
        crs.scoring -> crs.routingConfig "Reads champion/challenger routing" "Kubernetes API"
        crs.scoring -> crs.imageRegistry "Image pulled by kubelet" "Docker registry API"

        # ==================================================================
        # Relationships — operations, observability, tests
        # ==================================================================
        engineer -> crs "make k8s-* targets" "kubectl"
        engineer -> crs.grafana "Reads dashboards" "Web browser"
        engineer -> crs.elastic "Searches logs (Kibana)" "Kibana in a web browser"
        engineer -> crs.kafkaUi "Inspects topics and lag" "port-forward :8080"
        engineer -> crs.loadTest "Runs run_e2e_load_test.sh" "bash"
        engineer -> github "Pushes code" "git over HTTPS"
        crs.grafana -> crs.prometheus "PromQL" "HTTP"
        crs.elastic -> crs.api "Collects container stdout" "Filebeat DaemonSet"
        crs.elastic -> crs.bureauConsumer "Collects container stdout" "Filebeat DaemonSet"
        crs.elastic -> crs.dwhConsumer "Collects container stdout" "Filebeat DaemonSet"
        crs.elastic -> crs.feastStream "Collects container stdout" "Filebeat DaemonSet"
        crs.elastic -> crs.scoring "Collects container stdout" "Filebeat DaemonSet"
        crs.elastic -> crs.decisionRecorder "Collects container stdout" "Filebeat DaemonSet"
        crs -> registries "Pulls public and ngnquanq/* images" "HTTPS"

        crs.loadTest -> crs.pgbouncer "INSERT INTO loan_applications" "PostgreSQL :6432"
        crs.loadTest -> crs.tScoring "Reads decisions" "Kafka"
        crs.loadTest -> crs.tDlq "Counts failures" "Kafka"

        # ==================================================================
        # Relationships — current application, identity and audit runtime
        # ==================================================================
        crs.api.routes -> crs.api.apiKeyGuard "Every /api/v1 request passes through" "FastAPI Depends"
        crs.frontend -> crs.api.apiKeyGuard "Sends X-API-Key" "HTTP header"
        crs.feastStream.fWriter -> crs.feastStream.readiness "Reports arrivals" "In-process call"
        crs.feastStream.readiness -> crs.redis "SADD/EXPIRE + SET dispatched NX" "Redis Lua"
        crs.feastStream.readiness -> crs.tReady "Publishes once per application" "Kafka"
        crs.feastStream.readiness -> crs.tTimeout "Publishes when hard deadline expires with missing groups" "Kafka"
        crs.feastStream -> crs.tTimeout "Publishes hard-deadline event for incomplete feature sets" "Kafka"
        crs.scoring.sRoutes -> crs.scoring.sPolicy "decide(score)" "In-process call"
        crs.decisionRecorder -> crs.tScoring "Consumes decisions" "Kafka"
        crs.decisionRecorder -> crs.tTimeout "Consumes timeouts" "Kafka"
        crs.decisionRecorder -> crs.opsDb "Records the status, once" "asyncpg"
        crs.flink -> crs.featureCatalog "Sink column list generated from" "build-time" "Planned"
        applicant -> crs.keycloak "Registers, verifies email and signs in" "HTTPS"
        loanOfficer -> crs.staffIngress "Uses the staff portal" "HTTPS"
        underwriter -> crs.staffIngress "Works the review queue" "HTTPS"
        riskManager -> crs.staffIngress "Proposes and approves policy changes" "HTTPS" "Planned"
        auditor -> crs.staffIngress "Traces decisions" "HTTPS"
        loanOfficer -> crs.keycloak "Signs in with password + TOTP" "HTTPS"
        underwriter -> crs.keycloak "Signs in with password + TOTP" "HTTPS"
        riskManager -> crs.keycloak "Signs in with password + TOTP" "HTTPS"
        auditor -> crs.keycloak "Signs in with password + TOTP" "HTTPS"
        crs.ingress -> crs.applicantPortal "Routes the public host" "HTTP"
        crs.staffIngress -> crs.staffPortal "Routes the staff host" "HTTP"
        crs.staffPortal -> crs.keycloak "Authorization code + PKCE" "HTTPS"
        crs.applicantPortal -> crs.keycloak "Authorization code + PKCE" "HTTPS"
        crs.keycloak -> crs.keycloakDb "Stores realms, users, sessions" "JDBC"
        crs.staffPortal -> crs.api.routes "Calls the API as the user" "HTTP/JSON"
        crs.applicantPortal -> crs.api.routes "Calls the API as the user" "HTTP/JSON"
        crs.staffPortal -> crs.api.reviewRoutes "Review queue" "HTTP/JSON"
        crs.staffPortal -> crs.docStore "Browser uploads documents" "HTTPS PUT"
        crs.applicantPortal -> crs.docStore "Browser uploads documents" "HTTPS PUT"
        crs.api.routes -> crs.api.authn "Verifies the token" "FastAPI Depends"
        crs.api.reviewRoutes -> crs.api.authn "Every request: verify the bearer token" "FastAPI Depends"
        crs.api.authn -> crs.keycloak "Fetches and caches signing keys" "HTTPS"
        crs.api.routes -> crs.api.authz "authorize" "In-process call"
        crs.api.reviewRoutes -> crs.api.authz "authorize" "In-process call"
        crs.api.routes -> crs.api.auditWriter "Records every access" "In-process call"
        crs.api.reviewRoutes -> crs.api.auditWriter "Records claims" "In-process call"
        crs.api.reviewRoutes -> crs.opsDb "Claims and resolves manual reviews" "asyncpg"
        crs.api.reviewRoutes -> crs.auditDb "Reads the audit view" "asyncpg"
        crs.api.auditWriter -> crs.auditDb "INSERT audit_event (hash-chained)" "asyncpg"
        crs.decisionRecorder -> crs.auditDb "Records automated decisions" "asyncpg"
        crs.decisionRecorder -> crs.tDlq "Consumes failures for manual review" "Kafka"
        crs.mlflowWatcher -> crs.auditDb "Records model promotions" "asyncpg"
        crs.elastic -> crs.auditDb "Indexes audit_event for search" "Logstash JDBC input"
        crs.elastic -> crs.keycloak "Collects login and admin events" "Filebeat"
        crs.scoring.sRoutes -> crs.scoring.sExplainer "explain for every scored application" "In-process call" "Planned"
        crs.scoring.sExplainer -> crs.scoring.sPredict "Uses the loaded booster" "In-process call" "Planned"
        crs.scoring.sExplainer -> crs.featureCatalog "Maps features to reason codes" "build-time" "Planned"
        crs.scoring.sPolicy -> crs.scoring.sExplainer "Adds reason codes" "In-process call" "Planned"
        crs.feastApply -> crs.featureCatalog "Feature view schemas generated from" "build-time" "Planned"
        crs.scoring.sLoader -> crs.featureCatalog "Checks the feature set" "build-time" "Planned"
        crs.trainingRecipe -> crs.featureCatalog "Resolves model inputs" "import" "Planned"
        crs.workstationTraining -> crs.trainingRecipe "Calls fit/evaluate/register" "import" "Planned"
        crs.kfp.kTrain -> crs.trainingRecipe "Calls fit/evaluate/register" "import" "Planned"
        crs.trainingRecipe -> crs.mlflow "Logs metrics" "MLflow REST" "Planned"

        # ==================================================================
        # Deployment — as run from the Makefile
        # ==================================================================
        minikube = deploymentEnvironment "Minikube" {
            ws = deploymentNode "Developer workstation" "32 GB RAM minimum, holds data/ CSVs and runs notebooks + Locust." "macOS / Linux" {
                deploymentNode "Python environment" "conda env dataEngineer-env / venv" "Python 3.10+" {
                    containerInstance crs.workstationTraining
                    containerInstance crs.loadTest
                }
                mk = deploymentNode "Minikube profile mlops" "make k8s-up: 20 CPU, 24 GB RAM, 80 GB disk; addons ingress, metallb, metrics-server." "Minikube, Docker driver, Kubernetes v1.28.3" {
                    metricsServer = infrastructureNode "metrics-server" "Feeds HPAs (bureau, feature, feast-stream, MLflow)." "Kubernetes addon"
                    metallb = infrastructureNode "MetalLB" "LoadBalancer IPs for MinIO consoles." "Kubernetes addon"

                    nsIngress = deploymentNode "ns ingress-nginx" "Minikube ingress addon" "Namespace" {
                        ingressCtl = infrastructureNode "ingress-nginx controller" "Serves Ingresses api-gateway and frontend-ingress." "NGINX"
                        ingressI = containerInstance crs.ingress
                    }
                    deploymentNode "ns api-gateway" "Public entry: UI and API" "Namespace" {
                        deploymentNode "api-service" "Service api-service :80 -> 8000" "Deployment" "" 2 {
                            containerInstance crs.api
                        }
                        deploymentNode "frontend-service" "Service frontend-service :8501" "Deployment" {
                            containerInstance crs.frontend
                        }
                    }
                    nsData = deploymentNode "ns data-services" "Operational data, streaming and warehouse" "Namespace" {
                        deploymentNode "ops-postgres-0" "PVC-backed" "StatefulSet" {
                            containerInstance crs.opsDb
                        }
                        deploymentNode "ops-pgbouncer" "Service :6432" "Deployment" {
                            containerInstance crs.pgbouncer
                        }
                        deploymentNode "data-minio-server" "Service :9000, bucket loan-documents" "Deployment" {
                            containerInstance crs.docStore
                        }
                        deploymentNode "kafka-broker-0" "Single KRaft node; every topic lives here." "StatefulSet" {
                            containerInstance crs.kafka
                            containerInstance crs.tCdc
                            containerInstance crs.tAppFeatures
                            containerInstance crs.tExtRaw
                            containerInstance crs.tExt
                            containerInstance crs.tDwh
                            containerInstance crs.tReady
                            containerInstance crs.tScoring
                            containerInstance crs.tDlq
                        }
                        deploymentNode "schema-registry" "Service :8081" "Deployment" {
                            containerInstance crs.schemaRegistry
                        }
                        deploymentNode "kafka-ui" "Service :8080" "Deployment" {
                            containerInstance crs.kafkaUi
                        }
                        deploymentNode "debezium-connect" "+ init container registering the connector" "Deployment" {
                            containerInstance crs.debezium
                        }
                        deploymentNode "flink-jobmanager + flink-taskmanager x2" "8 task slots per TaskManager; jobs submitted by Jobs flink-submit-cdc / flink-submit-bureau" "Deployments" {
                            containerInstance crs.flink
                        }
                        bureauDep = deploymentNode "bureau-consumer" "HPA min 2 max 6 @70% CPU; requests 250m, limits 2 CPU" "Deployment" "" 2 {
                            bureauI = containerInstance crs.bureauConsumer
                        }
                        dwhDep = deploymentNode "feature-consumer" "HPA min 2 max 6 @70% CPU; requests 250m, limits 2 CPU" "Deployment" "" 2 {
                            dwhI = containerInstance crs.dwhConsumer
                        }
                        deploymentNode "clickhouse-server-0" "CPU request 2, limit 4 (raised after load test cycle 0)" "StatefulSet" {
                            containerInstance crs.chExternal
                            containerInstance crs.chDwh
                            containerInstance crs.chMart
                        }
                        deploymentNode "Batch jobs" "Run on demand by make k8s-load-dwh / k8s-core" "Jobs" {
                            containerInstance crs.chLoader
                            containerInstance crs.dbt
                        }
                    }
                    nsFeast = deploymentNode "ns feature-registry" "Feast and Redis" "Namespace" {
                        deploymentNode "feast-redis" "Service :6379, no persistence" "Deployment" {
                            containerInstance crs.redis
                        }
                        feastDep = deploymentNode "feast-stream" "HPA min 2 max 6" "Deployment" "" 2 {
                            feastI = containerInstance crs.feastStream
                        }
                        deploymentNode "feast-apply" "Run on deploy and on schema change" "Job" {
                            containerInstance crs.feastApply
                        }
                    }
                    nsKnative = deploymentNode "ns knative-serving / knative-eventing / kourier-system" "Knative control and data plane" "Namespaces" {
                        knServing = infrastructureNode "Knative Serving controllers" "activator, autoscaler, controller, net-kourier-controller." "Knative Serving"
                        knEventing = infrastructureNode "Knative Eventing + Kafka controllers" "eventing-controller, kafka-controller, kafka-source-dispatcher, kafka-channel-dispatcher (1 replica; scaling to 4 caused rebalancing storms), kafka-sink-receiver." "Knative Eventing 1.13 + eventing-kafka"
                    }
                    nsKserve = deploymentNode "ns kserve" "Eventing resources and InferenceServices" "Namespace" {
                        kserveCtl = infrastructureNode "kserve-controller-manager" "Reconciles InferenceServices (serverless mode, via Knative Serving)." "KServe"
                        kafkaSourceI = containerInstance crs.kafkaSource
                        sequenceI = containerInstance crs.sequence
                        outSinkI = containerInstance crs.outputSink
                        dlqSinkI = containerInstance crs.dlqSink
                        predictor = deploymentNode "credit-risk-vN-predictor" "Knative revision: KPA concurrency target 1, containerConcurrency 1, min 3 / max 10 pods, scale-down delay 60 s; requests 500m / 512Mi, limits 2 CPU / 1Gi" "InferenceService (KServe serverless)" "" 3 {
                            queueProxy = infrastructureNode "queue-proxy" "Knative sidecar in every predictor pod; logged connection resets to 127.0.0.1:3000 under load." "Sidecar"
                            scoringI = containerInstance crs.scoring
                        }
                    }
                    nsServing = deploymentNode "ns model-serving" "Bento storage, image build and registry" "Namespace" {
                        servingMinio = deploymentNode "serving-minio" "+ serving-minio-console" "Helm (MinIO)" {
                            servingStoreI = containerInstance crs.servingStore
                        }
                        deploymentNode "serving-watcher" "2 containers: watcher (python:3.10-slim) + docker:dind" "Deployment" {
                            containerInstance crs.servingWatcher
                        }
                        deploymentNode "docker-registry" "Service :5000" "Deployment" {
                            containerInstance crs.imageRegistry
                        }
                    }
                    deploymentNode "ns model-registry" "MLflow and promotion automation" "Namespace" {
                        deploymentNode "mlflow" "Service :80, port-forward :5000" "Helm (community chart)" {
                            containerInstance crs.mlflow
                        }
                        deploymentNode "mlflow-postgresql-0" "MLflow backend store" "StatefulSet" {
                            containerInstance crs.mlflowDb
                        }
                        deploymentNode "mlflow-minio" "MLflow artifact store" "Helm (MinIO)" {
                            containerInstance crs.mlflowArtifacts
                        }
                        deploymentNode "mlflow-watcher" "Polls every 10 s" "Deployment" {
                            containerInstance crs.mlflowWatcher
                        }
                        deploymentNode "bento-builder-vN" "Created per promotion" "Job" {
                            containerInstance crs.bentoBuilder
                        }
                    }
                    nsTraining = deploymentNode "ns training-data" "Training snapshots" "Namespace" {
                        trainingMinio = deploymentNode "training-minio" "+ console" "Helm (MinIO)" {
                            trainingStoreI = containerInstance crs.trainingStore
                        }
                    }
                    deploymentNode "ns kubeflow" "~15 images on first pull" "Namespace" {
                        deploymentNode "Kubeflow Pipelines 2.18.3" "ml-pipeline, Argo workflow controller, metadata, minio" "Kustomize manifests" {
                            containerInstance crs.kfp
                        }
                    }
                    nsRay = deploymentNode "ns ray" "KubeRay" "Namespace" {
                        kuberay = infrastructureNode "kuberay-operator" "Manages RayCluster CRDs." "KubeRay"
                        rayc = deploymentNode "raycluster-k8s" "1 head + 2 workers" "RayCluster" {
                            rayI = containerInstance crs.ray
                        }
                    }
                    deploymentNode "ns monitoring" "Metrics" "Namespace" {
                        deploymentNode "kube-prometheus-stack" "Prometheus, Grafana, exporters" "Helm" {
                            containerInstance crs.prometheus
                            containerInstance crs.grafana
                        }
                    }
                    deploymentNode "ns logging" "Often Pending on small machines" "Namespace" {
                        deploymentNode "ECK stack" "elastic-operator-0, elasticsearch-es-default-0, Kibana, Filebeat DaemonSet" "ECK operator" {
                            containerInstance crs.elastic
                        }
                    }
                    deploymentNode "ns tracing (not deployed by Makefile)" "Chart in platform/ops/k8s/tracing" "Namespace" "Optional" {
                        deploymentNode "jaeger" "NodePorts 30317 / 30318 / 30686" "Helm" {
                            containerInstance crs.jaeger
                        }
                    }
                }
            }

            # Infrastructure relationships
            minikube.ws.mk.nsIngress.ingressCtl -> minikube.ws.mk.nsIngress.ingressI "Implements Ingress rules" "NGINX"
            minikube.ws.mk.metricsServer -> minikube.ws.mk.nsData.bureauDep.bureauI "CPU metrics for HPA" "metrics.k8s.io"
            minikube.ws.mk.metricsServer -> minikube.ws.mk.nsData.dwhDep.dwhI "CPU metrics for HPA" "metrics.k8s.io"
            minikube.ws.mk.metricsServer -> minikube.ws.mk.nsFeast.feastDep.feastI "CPU metrics for HPA" "metrics.k8s.io"
            minikube.ws.mk.metallb -> minikube.ws.mk.nsServing.servingMinio.servingStoreI "LoadBalancer IP for console" "L2 ARP"
            minikube.ws.mk.metallb -> minikube.ws.mk.nsTraining.trainingMinio.trainingStoreI "LoadBalancer IP for console" "L2 ARP"
            minikube.ws.mk.nsKnative.knEventing -> minikube.ws.mk.nsKserve.kafkaSourceI "Delivers events" "Knative Eventing"
            minikube.ws.mk.nsKnative.knEventing -> minikube.ws.mk.nsKserve.sequenceI "Delivers to the step" "Knative Eventing"
            minikube.ws.mk.nsKnative.knEventing -> minikube.ws.mk.nsKserve.outSinkI "kafka-sink-receiver produces" "Knative Eventing"
            minikube.ws.mk.nsKnative.knEventing -> minikube.ws.mk.nsKserve.dlqSinkI "kafka-sink-receiver produces" "Knative Eventing"
            minikube.ws.mk.nsKserve.kserveCtl -> minikube.ws.mk.nsKserve.predictor.scoringI "Reconciles the service" "KServe"
            minikube.ws.mk.nsKnative.knServing -> minikube.ws.mk.nsKserve.predictor.queueProxy "Activator buffers" "Knative Serving"
            minikube.ws.mk.nsKserve.predictor.queueProxy -> minikube.ws.mk.nsKserve.predictor.scoringI "Enforces containerConcurrency 1" "HTTP"
            minikube.ws.mk.nsRay.kuberay -> minikube.ws.mk.nsRay.rayc.rayI "Manages head and workers" "KubeRay"
        }

        // Dev/test is one Minikube cluster backed by an AWS Emulator. The
        // architecture is derived from the deployment manifests; the view does
        // not claim a live cluster conformance check.
        lab = deploymentEnvironment "Lab" {
            labHost = deploymentNode "Lab machine" "Dev and test share this host; Minikube runs workloads and AWS Emulator provides AWS APIs." "Developer workstation" {
                labCluster = deploymentNode "Minikube cluster" "Kubernetes workloads; ENV=test target overlays." "Minikube" {
                    deploymentNode "Ingress and identity" "Public/staff ingress, Keycloak and portals." "Kubernetes" {
                        containerInstance crs.ingress
                        containerInstance crs.staffIngress
                        containerInstance crs.keycloak
                        containerInstance crs.keycloakDb
                        containerInstance crs.staffPortal
                        containerInstance crs.applicantPortal
                    }
                    deploymentNode "Application and decisions" "Application API, decision recorder and operational state." "Kubernetes" {
                        containerInstance crs.api
                        containerInstance crs.decisionRecorder
                        containerInstance crs.opsDb
                        containerInstance crs.auditDb
                        containerInstance crs.docStore
                    }
                    deploymentNode "Streaming and features" "CDC, Kafka, Flink, Feast and Redis." "Kubernetes" {
                        containerInstance crs.debezium
                        containerInstance crs.kafka
                        containerInstance crs.flink
                        containerInstance crs.bureauConsumer
                        containerInstance crs.dwhConsumer
                        containerInstance crs.feastStream
                        containerInstance crs.redis
                    }
                    deploymentNode "Scoring and model lifecycle" "Knative scoring path, Triton and in-cluster promotion." "Kubernetes" {
                        containerInstance crs.kafkaSource
                        containerInstance crs.sequence
                        containerInstance crs.outputSink
                        containerInstance crs.dlqSink
                        containerInstance crs.scoring
                        containerInstance crs.triton
                        containerInstance crs.routingConfig
                        containerInstance crs.servingWatcher
                        containerInstance crs.imageRegistry
                        containerInstance crs.servingStore
                    }
                }
                emulator = infrastructureNode "AWS Emulator" "AWS API compatibility layer; state in EMULATOR_STATE_DIR. IAM/KMS/MSK fidelity is limited." "AWS Emulator v1.0.757"
            }
        }

        // Production target definitions are represented from Terraform and
        // Kustomize configuration. Neither view asserts a production apply.
        eksOss = deploymentEnvironment "EKS-OSS" {
            prodA = deploymentNode "AWS production account — eks-oss (configuration only)" "Static Terraform/Kustomize review; production runtime not verified." "AWS" {
                eksA = deploymentNode "Amazon EKS" "Open-source data plane." "Kubernetes" {
                    deploymentNode "Application, identity and portals" "Kustomize workloads." "Kubernetes" {
                        containerInstance crs.api
                        containerInstance crs.decisionRecorder
                        containerInstance crs.keycloak
                        containerInstance crs.keycloakDb
                        containerInstance crs.staffPortal
                        containerInstance crs.applicantPortal
                        containerInstance crs.auditDb
                    }
                    deploymentNode "Open-source data services" "PostgreSQL, Kafka, Redis, ClickHouse and Flink run in EKS." "Kubernetes" {
                        containerInstance crs.opsDb
                        containerInstance crs.kafka
                        containerInstance crs.redis
                        containerInstance crs.chExternal
                        containerInstance crs.chDwh
                        containerInstance crs.chMart
                        containerInstance crs.flink
                    }
                    deploymentNode "MinIO" "In-cluster object storage for documents, training snapshots and serving artifacts." "Kubernetes" {
                        containerInstance crs.servingStore
                        containerInstance crs.trainingStore
                        containerInstance crs.docStore
                    }
                    deploymentNode "Scoring and promotion" "Triton, promoter, Feast and Knative scoring path." "Kubernetes" {
                        containerInstance crs.scoring
                        containerInstance crs.triton
                        containerInstance crs.routingConfig
                        containerInstance crs.servingWatcher
                        containerInstance crs.feastStream
                        containerInstance crs.sequence
                        containerInstance crs.outputSink
                        containerInstance crs.dlqSink
                    }
                }
                infraKmsA = infrastructureNode "AWS KMS" "Encryption keys with rotation." "AWS"
                infraSecretsA = infrastructureNode "AWS Secrets Manager" "Secrets delivered by External Secrets Operator using IRSA." "AWS"
                infraEcrA = infrastructureNode "Amazon ECR" "Immutable application images with scan on push." "AWS"
            }
        }

        awsManaged = deploymentEnvironment "AWS-Managed" {
            prodB = deploymentNode "AWS production account — aws-managed (configuration only)" "Static Terraform/Kustomize review; production runtime not verified." "AWS" {
                eksB = deploymentNode "Amazon EKS" "Application and open-source workloads." "Kubernetes" {
                    deploymentNode "Application, identity and portals" "Kustomize workloads." "Kubernetes" {
                        containerInstance crs.api
                        containerInstance crs.decisionRecorder
                        containerInstance crs.keycloak
                        containerInstance crs.keycloakDb
                        containerInstance crs.staffPortal
                        containerInstance crs.applicantPortal
                    }
                    deploymentNode "Open-source workloads" "ClickHouse, Flink, Triton and model promoter remain on EKS." "Kubernetes" {
                        containerInstance crs.chExternal
                        containerInstance crs.chDwh
                        containerInstance crs.chMart
                        containerInstance crs.flink
                        containerInstance crs.scoring
                        containerInstance crs.triton
                        containerInstance crs.routingConfig
                        containerInstance crs.servingWatcher
                        containerInstance crs.feastStream
                    }
                }
                deploymentNode "Amazon RDS PostgreSQL" "Logical replication enabled for Debezium." "AWS managed database" {
                    containerInstance crs.opsDb
                    containerInstance crs.auditDb
                }
                deploymentNode "Amazon MSK" "TLS and SASL/SCRAM; multi-broker Kafka." "AWS managed streaming" {
                    containerInstance crs.kafka
                }
                deploymentNode "Amazon ElastiCache Redis" "Redis 7.1 online feature store and coordination." "AWS managed cache" {
                    containerInstance crs.redis
                }
                deploymentNode "Amazon S3" "Model and training artifacts." "AWS S3" {
                    containerInstance crs.servingStore
                    containerInstance crs.trainingStore
                    containerInstance crs.docStore
                }
                infraKmsB = infrastructureNode "AWS KMS" "Encryption keys with rotation." "AWS"
                infraSecretsB = infrastructureNode "AWS Secrets Manager" "Secrets delivered by External Secrets Operator using IRSA." "AWS"
                infraEcrB = infrastructureNode "Amazon ECR" "Immutable application images with scan on push." "AWS"
            }
        }
    }

    views {
        properties {
            "structurizr.sort" "key"
        }

        # ------------------------------------------------------------------
        # Level 1
        # ------------------------------------------------------------------
        systemLandscape "L0-Landscape" "Everything the platform touches." {
            include *
            exclude "element.tag==Planned"
            autoLayout tb 100 72
        }

        systemContext crs "L1-Context" "System context: who uses the platform and what it depends on." {
            include *
            exclude "element.tag==Planned"
            autoLayout tb 100 72
        }

        # ------------------------------------------------------------------
        # Level 2 — containers (one overview + one view per plane)
        # ------------------------------------------------------------------
        container crs "L2-All" "Current runtime: portals, CDC-driven features, readiness, Knative/Triton scoring, status recording and model promotion." {
            include applicant scientist crs.ingress crs.staffIngress crs.staffPortal crs.applicantPortal crs.keycloak crs.sessionRedis crs.api crs.opsDb crs.decisionRecorder crs.debezium crs.kafka crs.flink crs.bureauConsumer crs.dwhConsumer crs.feastStream crs.redis crs.tReady crs.tTimeout crs.sequence crs.scoring crs.servingWatcher crs.mlflow crs.kfp
            autoLayout lr 100 72
        }

        container crs "L2-1-Intake" "Applicant and staff portals submit to the API; Debezium alone publishes application CDC." {
            include applicant loanOfficer crs.ingress crs.staffIngress crs.staffPortal crs.applicantPortal crs.keycloak crs.sessionRedis crs.api crs.opsDb crs.pgbouncer crs.docStore crs.debezium crs.tCdc
            autoLayout lr 100 72
        }

        container crs "L2-2-Feature-Pipeline" "From one change event to three feature groups, the online store and a readiness event." {
            include crs.tCdc crs.flink crs.bureauConsumer crs.dwhConsumer crs.tAppFeatures crs.tExt crs.tDwh crs.chExternal crs.chMart crs.feastStream crs.redis crs.tReady
            exclude crs.tExtRaw
            autoLayout lr 100 72
        }

        container crs "L2-3-Scoring" "Readiness or timeout enters the event path; Triton scoring and the recorder produce a durable decision or manual-review status." {
            include crs.tReady crs.tTimeout crs.tDlq crs.kafkaSource crs.sequence crs.scoring crs.triton crs.outputSink crs.dlqSink crs.tScoring crs.redis crs.servingWatcher crs.routingConfig crs.decisionRecorder crs.opsDb crs.auditDb
            autoLayout lr 100 72
        }

        container crs "L2-4-Warehouse" "Batch: source files, ClickHouse, feature tables, training snapshot." {
            include engineer kaggle crs.chLoader crs.chDwh crs.chExternal crs.dbt crs.chMart crs.trainingStore
            autoLayout lr 100 72
        }

        container crs "L2-5-Model-Lifecycle" "Train and register in MLflow; the promoter validates bundles and reconciles Triton routing." {
            include scientist crs.workstationTraining crs.trainingStore crs.kfp crs.ray crs.mlflow crs.mlflowWatcher crs.servingWatcher crs.scoring crs.servingStore crs.imageRegistry
            autoLayout lr 100 72
        }

        container crs "L2-6-Ops" "Operations: metrics, dashboards, logs and traces." {
            include engineer crs.prometheus crs.grafana crs.elastic crs.jaeger crs.api crs.bureauConsumer crs.dwhConsumer crs.scoring crs.decisionRecorder
            autoLayout lr 100 72
        }

        container crs "L2-7-Kafka-Topology" "Every producer and consumer of every topic." {
            include "element.tag==Topic"
            include crs.api crs.debezium crs.flink crs.bureauConsumer crs.dwhConsumer crs.feastStream crs.kafkaSource crs.outputSink crs.dlqSink crs.loadTest crs.decisionRecorder crs.schemaRegistry crs.kafkaUi
            exclude "element.tag==Planned"
            autoLayout tb 100 72
        }

        container crs "L2-7-Feature-Topics" "Feature topic producers and consumers." {
            include crs.tCdc crs.tAppFeatures crs.tExtRaw crs.tExt crs.tDwh crs.flink crs.bureauConsumer crs.dwhConsumer crs.feastStream
            autoLayout tb 100 80
        }
        container crs "L2-7-Decision-Topics" "Readiness, scoring and decision delivery topics." {
            include crs.tReady crs.tTimeout crs.tScoring crs.tDlq crs.feastStream crs.kafkaSource crs.outputSink crs.dlqSink crs.decisionRecorder
            autoLayout tb 100 80
        }

        # ------------------------------------------------------------------
        # Level 3 — components
        # ------------------------------------------------------------------
        component crs.staffPortal "L3-Staff-Portal" {
            include crs.staffPortal.auth crs.staffPortal.sessions crs.staffPortal.review crs.keycloak crs.sessionRedis crs.api
            autoLayout tb 100 72
        }

        component crs.applicantPortal "L3-Applicant-Portal" {
            include crs.applicantPortal.auth crs.applicantPortal.sessions crs.applicantPortal.intake crs.keycloak crs.sessionRedis crs.api
            autoLayout tb 100 72
        }

        component crs.decisionRecorder "L3-Decision-Recorder" {
            include crs.decisionRecorder.consume crs.decisionRecorder.dispatch crs.decisionRecorder.persist crs.opsDb
            autoLayout tb 100 72
        }

        component crs.servingWatcher "L3-Model-Promoter" {
            include crs.servingWatcher.registry crs.servingWatcher.reconcile crs.servingWatcher.publish crs.mlflow crs.triton crs.routingConfig
            autoLayout tb 100 72
        }

        component crs.airflow "L3-Airflow" {
            include crs.airflow.sync crs.airflow.publish crs.airflow.retrain crs.opsDb crs.dbt crs.kfp
            autoLayout tb 100 72
        }

        container crs "L2-8-Reporting" {
            include crs.opsDb crs.airflow crs.dbt crs.chMart crs.superset
            autoLayout tb 100 72
        }

        component crs.api "L3-API" "Clean Architecture layers inside the Loan Application API." {
            include crs.api.routes crs.api.workflow crs.api.domain crs.api.repo crs.api.docAdapter crs.opsDb crs.docStore
            autoLayout lr 100 72
        }
        component crs.flink "L3-Flink" "The two PyFlink jobs and their UDFs." {
            include crs.flink.cdcJob crs.flink.cdcUdfs crs.flink.bureauJob crs.flink.bureauUdfs
            autoLayout tb 100 72
        }
        component crs.bureauConsumer "L3-Bureau-Service" "External bureau service internals." {
            include crs.bureauConsumer.bLoop crs.bureauConsumer.bExtract crs.bureauConsumer.bClient crs.bureauConsumer.bProducer crs.chExternal
            autoLayout tb 100 72
        }
        component crs.dwhConsumer "L3-DWH-Service" "DWH features service internals." {
            include crs.dwhConsumer.dLoop crs.dwhConsumer.dExtract crs.dwhConsumer.dClient crs.dwhConsumer.dFlatten crs.chMart
            autoLayout lr 100 72
        }
        component crs.feastStream "L3-Feast-Materialiser" "Micro-batching and 3-source completeness coordination." {
            include crs.feastStream.fConsumers crs.feastStream.fBuffers crs.feastStream.fWriter crs.feastStream.readiness crs.redis crs.tReady crs.tTimeout
            autoLayout lr 100 72
        }
        component crs.scoring "L3-Scoring-Service" "Components of the Knative scoring service." {
            include crs.scoring.sRoutes crs.scoring.sFeast crs.scoring.sMapper crs.scoring.sPredict crs.scoring.sPolicy crs.scoring.sEvent crs.triton
            autoLayout tb 100 72
        }
        component crs.kfp "L3-Training-Pipeline" "Kubeflow pipeline steps." {
            include crs.kfp.kFetch crs.kfp.kRay crs.kfp.kTrain crs.trainingStore crs.mlflow
            autoLayout lr 100 72
        }
        component crs.dbt "L3-dbt" "dbt layers." {
            include crs.dbt.stg crs.dbt.marts crs.chDwh crs.chMart
            autoLayout lr 100 72
        }

        # ------------------------------------------------------------------
        # Dynamic views (sequence flows). Detailed Mermaid sequence diagrams with
        # alternatives and failure paths live in docs/architecture/sequences.md.
        # ------------------------------------------------------------------
        dynamic crs "D1-Submit-Application" "Current path: an applicant signs in to the portal, submits an application and the database CDC event starts feature processing." {
            applicant -> crs.ingress "Opens applicant portal"
            crs.ingress -> crs.applicantPortal "Routes the public host"
            crs.applicantPortal -> crs.keycloak "OIDC sign-in"
            crs.applicantPortal -> crs.api "POST /api/v1/applications"
            crs.api -> crs.opsDb "Insert and commit application"
            crs.debezium -> crs.opsDb "Reads the committed row from the WAL"
            crs.debezium -> crs.tCdc "Publishes CDC change event; API does not write the scoring topic"
            autoLayout lr 100 72
        }

        dynamic crs "D2-Feature-Engineering" "S2: one change event fans out into three feature groups and a readiness signal. Branches A, B and C run concurrently; they are listed one after another only for numbering." {
            crs.flink -> crs.tCdc "[A] Reads the change event"
            crs.flink -> crs.tAppFeatures "[A] Publishes applicant features"
            crs.feastStream -> crs.tAppFeatures "[A applicant] Consumes"
            crs.bureauConsumer -> crs.tCdc "[B bureau] Reads the change event"
            crs.bureauConsumer -> crs.chExternal "[B] Looks up bureau data"
            crs.bureauConsumer -> crs.tExtRaw "[B] Publishes raw bureau data"
            crs.flink -> crs.tExtRaw "[B] Reads the raw data"
            crs.flink -> crs.tExt "[B] Publishes bureau features"
            crs.feastStream -> crs.tExt "[B bureau] Consumes"
            crs.dwhConsumer -> crs.tCdc "[C history] Reads the change event"
            crs.dwhConsumer -> crs.chMart "[C] Looks up internal history"
            crs.dwhConsumer -> crs.tDwh "[C history] Publishes flat mart record"
            crs.feastStream -> crs.tDwh "[C history] Consumes"
            crs.feastStream -> crs.redis "Batch write to DB 0"
            crs.feastStream -> crs.tReady "SCARD == 3 -> publish"
            crs.feastStream -> crs.tTimeout "Hard deadline expires with one or more groups missing"
            autoLayout tb 100 72
        }

        dynamic crs "D3-Score-Application" "A complete feature set reaches Triton; the decision recorder writes a status, while hard timeouts and failures become manual review." {
            crs.kafkaSource -> crs.tReady "Consumes"
            crs.kafkaSource -> crs.sequence "Sends the event"
            crs.sequence -> crs.scoring "Requests a score"
            crs.scoring -> crs.servingStore "FeatureStore() loads registry.db"
            crs.scoring -> crs.redis "get_online_features from 3 views"
            crs.scoring -> crs.routingConfig "Reads champion/challenger routing"
            crs.scoring -> crs.triton "Requests versioned inference"
            crs.sequence -> crs.outputSink "Reply"
            crs.outputSink -> crs.tScoring "Produce decision JSON"
            crs.decisionRecorder -> crs.tScoring "Consumes decision and commits after status write"
            crs.decisionRecorder -> crs.opsDb "Idempotently records decision/status"
            crs.decisionRecorder -> crs.tTimeout "Consumes hard-timeout event and records manual review"
            crs.sequence -> crs.dlqSink "On 3 failed retries: dead letter"
            crs.dlqSink -> crs.tDlq "Produce failed event"
            crs.decisionRecorder -> crs.tDlq "Consumes scoring failure for manual review"
            autoLayout tb 100 72
        }
        dynamic crs "D4-Upload-Document" "S4: an applicant document is uploaded with a presigned URL." {
            crs.applicantPortal -> crs.api "POST /api/v1/presigned-url"
            crs.api -> crs.docStore "presigned_put_object"
            crs.applicantPortal -> crs.docStore "Browser PUTs file bytes to the presigned URL"
            crs.applicantPortal -> crs.api "Submits the application"
            crs.api -> crs.opsDb "Stores document references"
            autoLayout lr 100 72
        }

        dynamic crs "D5-Warehouse-Bootstrap" "S5: CSVs become marts and a training snapshot (make k8s-load-dwh, k8s-dbt, k8s-export-training-snapshot)." {
            engineer -> crs.chLoader "make k8s-load-dwh"
            crs.chLoader -> kaggle "Read CSVs from /mnt/data"
            crs.chLoader -> crs.chDwh "CREATE + INSERT internal tables"
            crs.chLoader -> crs.chExternal "CREATE + INSERT bureau"
            crs.dbt -> crs.chDwh "Staging views"
            crs.dbt -> crs.chExternal "Bureau source for mart_bureau_features"
            crs.dbt -> crs.chMart "CREATE TABLE mart_*"
            engineer -> crs.chMart "make k8s-export-training-snapshot"
            crs.chMart -> crs.trainingStore "INSERT INTO FUNCTION s3"
            autoLayout lr 100 72
        }

        dynamic crs "D6-Train-and-Register" "S6: both training paths end in the MLflow registry." {
            scientist -> crs.workstationTraining "Tunes and picks a model"
            crs.workstationTraining -> kaggle "Read complete_feature_dataset.csv"
            crs.workstationTraining -> crs.mlflow "Log run, register credit_risk_model"
            scientist -> crs.kfp "Run training pipeline"
            crs.kfp -> crs.trainingStore "fetch_minio_snapshot"
            crs.kfp -> crs.ray "ray_tune_hyperparams (ASHA)"
            crs.kfp -> crs.mlflow "train_and_register (bootstrap CIs)"
            crs.mlflow -> crs.mlflowArtifacts "Store model + feast_metadata.yaml"
            crs.mlflow -> crs.mlflowDb "Store run + model version"
            autoLayout lr 100 72
        }

        dynamic crs "D7-Promote-to-Serving" "Current promotion: the promoter validates the MLflow champion, checks parity in Triton, then updates the routing ConfigMap; failures leave active routing unchanged." {
            scientist -> crs.mlflow "Assigns champion/challenger aliases after approval"
            crs.servingWatcher -> crs.mlflow "Reads desired aliases, model bundle and validation metadata"
            crs.servingWatcher -> crs.servingStore "Publishes immutable, verified model bundle"
            crs.servingWatcher -> crs.triton "Loads model version and checks parity"
            crs.servingWatcher -> crs.routingConfig "Writes champion/challenger/previous routing only after checks pass"
            crs.scoring -> crs.routingConfig "Reads active routing"
            autoLayout tb 100 72
        }
        # ------------------------------------------------------------------
        # Target views (planned elements in dashed green). One per handoff package.
        # ------------------------------------------------------------------
        container crs "T-E2-Feature-Catalog" "E2 target: one feature catalog feeds Flink, Feast, training and the scoring check." {
            include crs.featureCatalog crs.flink crs.feastApply crs.trainingRecipe crs.workstationTraining crs.kfp crs.scoring crs.tAppFeatures crs.feastStream crs.servingStore
            autoLayout tb 100 72
        }
        component crs.feastStream "T-E3-Readiness" "Current readiness and hard-timeout coordination." {
            include *
            autoLayout lr 100 72
        }
        container crs "T-E5-Decision-Delivery" "Current runtime: decisions, hard timeouts and scoring failures are recorded and readable through the API." {
            include applicant crs.ingress crs.staffIngress crs.staffPortal crs.applicantPortal crs.keycloak crs.sessionRedis crs.api crs.opsDb crs.decisionRecorder crs.tScoring crs.tTimeout crs.tDlq crs.outputSink crs.sequence crs.scoring crs.feastStream crs.auditDb
            autoLayout tb 100 72
        }
        component crs.scoring "T-E5-Scoring-Policy" "Current scoring path applies the active decision policy." {
            include *
            autoLayout tb 100 72
        }
        container crs "T-E6-Governed-Model" "E6 target: one training recipe, catalog-checked features, fairness and lineage logged to MLflow." {
            include scientist crs.workstationTraining crs.kfp crs.trainingRecipe crs.featureCatalog crs.mlflow crs.mlflowArtifacts crs.mlflowWatcher crs.bentoBuilder crs.scoring github
            autoLayout tb 100 72
        }
        component crs.api "T-E9-API-Security" "E9 target: API key guard on versioned routes; kept for the load-test client once E11 ships." {
            include crs.api.routes crs.api.apiKeyGuard crs.applicantPortal crs.staffPortal crs.ingress crs.staffIngress
            autoLayout lr 100 72
        }
        dynamic crs "T-E5-Decision-Flow" "E5 target flow: from readiness to a status the applicant can read." {
            crs.feastStream -> crs.tReady "Publish feature_ready once (E3)"
            crs.sequence -> crs.scoring "POST /v1/score-by-id"
            crs.sequence -> crs.outputSink "Decision event"
            crs.outputSink -> crs.tScoring "Produce"
            crs.decisionRecorder -> crs.tScoring "Consume (manual commit)"
            crs.decisionRecorder -> crs.opsDb "Insert status row (idempotent)"
            crs.applicantPortal -> crs.api "GET /api/v1/applications/{id}/status"
            crs.api -> crs.opsDb "Read latest status row"
            autoLayout tb 100 72
        }

        systemContext crs "T-L1-Context" "Current context: staff and self-service channels with identity and audit services." {
            include *
            autoLayout tb 100 72
        }
        container crs "T-E11-Identity-Access" "Current runtime: staff and applicants authenticate with Keycloak; the API authorizes and audits access." {
            include applicant loanOfficer underwriter riskManager auditor crs.ingress crs.staffIngress crs.staffPortal crs.applicantPortal crs.keycloak crs.keycloakDb crs.api crs.opsDb crs.auditDb
            autoLayout lr 100 72
        }
        component crs.api "T-E11-API-Authz" "Current API path: token verification, authorization policy and audit writes." {
            include crs.api.routes crs.api.reviewRoutes crs.api.authn crs.api.authz crs.api.auditWriter crs.api.workflow crs.api.repo crs.staffPortal crs.applicantPortal crs.keycloak crs.opsDb crs.auditDb
            autoLayout lr 100 72
        }
        container crs "T-E12-Portals" "Current runtime: applicant and staff portals replace the retired Streamlit form." {
            include applicant loanOfficer underwriter riskManager auditor crs.ingress crs.staffIngress crs.staffPortal crs.applicantPortal crs.keycloak crs.api crs.docStore
            autoLayout lr 100 72
        }
        container crs "T-E13-Audit-Trail" "Current runtime: access, decision and promotion events are written to the audit log." {
            include auditor crs.staffIngress crs.staffPortal crs.api crs.decisionRecorder crs.servingWatcher crs.keycloak crs.auditDb crs.elastic
            autoLayout lr 100 72
        }
        component crs.scoring "T-E14-Explainability" "E14 target: SHAP attributions become catalog reason codes on every adverse decision." {
            include crs.scoring.sRoutes crs.scoring.sFeast crs.scoring.sPredict crs.scoring.sExplainer crs.scoring.sPolicy crs.scoring.sEvent crs.featureCatalog crs.sequence
            autoLayout lr 100 72
        }
        container crs "T-E15-Failover" "E15 target: any scoring or feature failure ends in manual review, never in an automatic approval." {
            include underwriter crs.staffIngress crs.staffPortal crs.api crs.opsDb crs.decisionRecorder crs.tTimeout crs.tScoring crs.tDlq crs.dlqSink crs.sequence crs.scoring crs.feastStream
            autoLayout lr 100 72
        }
        dynamic crs "T-D11-Staff-Submit" "E11/E12 target flow: a loan officer signs in with MFA and submits an application for a walk-in customer." {
            loanOfficer -> crs.staffIngress "Opens the staff portal"
            crs.staffIngress -> crs.staffPortal "Routes the staff host"
            crs.staffPortal -> crs.keycloak "Redirect: authorization code + PKCE"
            loanOfficer -> crs.keycloak "Password + TOTP"
            crs.staffPortal -> crs.keycloak "Exchange code for tokens"
            crs.staffPortal -> crs.api "POST /api/v1/applications"
            crs.api -> crs.keycloak "JWKS (cached)"
            crs.api -> crs.opsDb "INSERT with channel=staff"
            crs.api -> crs.auditDb "audit_event submit_application allowed"
            autoLayout lr 100 72
        }
        dynamic crs "T-D12-Applicant-Self-Service" "E12/E14 target flow: an applicant registers, applies online and reads the decision with its reasons." {
            applicant -> crs.ingress "Opens the applicant portal"
            crs.ingress -> crs.applicantPortal "Routes the public host"
            crs.applicantPortal -> crs.keycloak "Redirect: register or sign in"
            applicant -> crs.keycloak "Verifies email, signs in"
            crs.applicantPortal -> crs.api "POST /api/v1/presigned-url"
            crs.applicantPortal -> crs.docStore "Browser PUTs the document"
            crs.applicantPortal -> crs.api "POST /api/v1/applications"
            crs.api -> crs.opsDb "INSERT application"
            crs.api -> crs.auditDb "audit_event submit_application allowed"
            crs.applicantPortal -> crs.api "GET /api/v1/applications//decision"
            crs.api -> crs.opsDb "Read decision"
            autoLayout lr 100 72
        }
        dynamic crs "T-D13-Review-and-Audit" "E5/E13 target flow: an under-review decision is resolved by an underwriter and traced by an auditor." {
            crs.decisionRecorder -> crs.opsDb "Records a review decision"
            crs.decisionRecorder -> crs.auditDb "audit_event decision"
            underwriter -> crs.staffIngress "Opens the review queue"
            crs.staffIngress -> crs.staffPortal "Routes the staff host"
            crs.staffPortal -> crs.api "POST /api/v1/reviews/{id}/claim"
            crs.api -> crs.opsDb "Check reviewer is not the submitter"
            crs.staffPortal -> crs.api "POST /api/v1/reviews//decision"
            crs.api -> crs.opsDb "Insert approved status row"
            crs.api -> crs.auditDb "audit_event override"
            auditor -> crs.staffIngress "Opens the decision trace"
            crs.staffPortal -> crs.api "Reads the audit trail"
            crs.api -> crs.auditDb "Reads and verifies the trail"
            autoLayout lr 100 72
        }
        dynamic crs "T-D15-Scoring-Outage" "E15 target flow: the scoring service is down; the application goes to manual review, not to approval." {
            crs.sequence -> crs.scoring "POST /v1/score-by-id fails"
            crs.sequence -> crs.dlqSink "After 3 retries: dead letter"
            crs.dlqSink -> crs.tDlq "Produce failed event"
            crs.decisionRecorder -> crs.tDlq "Consume"
            crs.decisionRecorder -> crs.opsDb "manual_review"
            crs.decisionRecorder -> crs.auditDb "audit_event decision (fallback)"
            underwriter -> crs.staffIngress "Sees the application in the queue"
            autoLayout lr 100 72
        }
        deployment crs lab "T-Deploy-Target" "Current dev/test lab deployment; configuration reviewed, live runtime conformance not asserted." {
            include *
            autoLayout lr 100 72
        }

        # ------------------------------------------------------------------
        # Deployment
        # ------------------------------------------------------------------
        deployment crs minikube "Deploy-Minikube-All" "Historical Minikube baseline. The current dev/test stack is shown in Deploy-Lab." {
            include *
            autoLayout tb 100 72
        }
        deployment crs minikube "Deploy-Minikube-RealTime" "Only the request path: intake -> CDC -> features -> scoring." {
            include crs.ingress crs.frontend crs.api crs.opsDb crs.debezium crs.kafka crs.tCdc crs.tAppFeatures crs.tExtRaw crs.tExt crs.tDwh crs.tReady crs.tScoring crs.tDlq crs.flink crs.bureauConsumer crs.dwhConsumer crs.chExternal crs.chMart crs.feastStream crs.redis crs.kafkaSource crs.sequence crs.scoring crs.triton crs.outputSink crs.dlqSink crs.servingStore
            autoLayout tb 100 72
        }
        deployment crs lab "Deploy-Lab" "Dev/test lab: Minikube workloads plus the AWS Emulator. Configuration-based view; live runtime conformance is not asserted." {
            include lab.labHost
            exclude "relationship.tag==Relationship"
            autoLayout tb 100 72
        }
        deployment crs eksOss "Deploy-EKS-OSS" "Production target A: EKS runs the open-source data plane; Terraform/Kustomize reviewed, production runtime not verified." {
            include eksOss.prodA
            exclude "relationship.tag==Relationship"
            autoLayout tb 100 72
        }
        deployment crs awsManaged "Deploy-AWS-Managed" "Production target B: RDS, MSK and ElastiCache; Terraform/Kustomize reviewed, production runtime not verified." {
            include awsManaged.prodB
            exclude "relationship.tag==Relationship"
            autoLayout tb 100 72
        }

        # ------------------------------------------------------------------
        # Styles
        # ------------------------------------------------------------------
        styles {
            element "Element" {
                color #ffffff
                fontSize 20
            }
            element "Person" {
                shape person
                background #08427b
            }
            element "Software System" {
                background #1168bd
            }
            element "External" {
                background #8c8c8c
            }
            element "Container" {
                background #438dd5
            }
            element "Component" {
                background #85bbf0
                color #000000
            }
            element "Web" {
                shape WebBrowser
            }
            element "Database" {
                shape cylinder
                background #2e7d5b
            }
            element "Storage" {
                shape folder
                background #2e7d5b
            }
            element "Topic" {
                shape pipe
                background #d9822b
            }
            element "Eventing" {
                shape hexagon
                background #7a4fb3
            }
            element "Controller" {
                shape robot
                background #5b6770
            }
            element "Job" {
                shape box
                background #5b6770
            }
            element "Infra" {
                background #5b6770
            }
            element "Tool" {
                background #5b6770
            }
            element "Workstation" {
                shape component
                background #6b5b95
            }
            element "Compute" {
                background #6b5b95
            }
            element "Observability" {
                background #3a6b35
            }
            element "Test" {
                background #8a6d3b
            }
            element "Optional" {
                border dashed
                opacity 70
            }
            element "Unused" {
                border dashed
                opacity 50
            }
            element "Risk" {
                stroke #d62728
                strokeWidth 6
            }
            element "Planned" {
                stroke #2e7d32
                strokeWidth 6
                border dashed
            }
            element "Library" {
                shape component
            }
            element "Gap" {
                background #ffffff
                color #d62728
                stroke #d62728
                border dashed
            }
            element "Deployment Node" {
                color #000000
            }
            element "Infrastructure Node" {
                background #e6e6e6
                color #000000
            }
            relationship "Relationship" {
                fontSize 17
            }
            relationship "Risk" {
                color #d62728
                thickness 4
            }
            relationship "Gap" {
                color #d62728
                style dashed
            }
            relationship "Planned" {
                color #2e7d32
                style dashed
                thickness 3
            }
            relationship "Optional" {
                style dotted
                color #888888
            }
        }
    }

    configuration {
        scope softwaresystem
    }
}
