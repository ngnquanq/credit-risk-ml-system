workspace "Home Credit Risk Platform" "Source-backed C4 architecture from repository excerpts" {

    model {
        applicant = person "Applicant" "Public loan applicant submitting applications" "Person"
        staff = person "Staff" "Lender staff reviewing cases and operations" "Person"

        credit_platform = softwareSystem "Credit Risk Platform" "Handles loan intake, feature streaming, scoring, decision recording, reporting, and model lifecycle" "Software System" {
            applicant_portal = container "Applicant Portal" "Public intake BFF managing browser sessions" "Next.js App Router, TypeScript" "Container" {
                app_auth_routes = component "Auth Routes" "Handles login, callback, and logout" "Next.js App Router" "Component"
                app_oidc_client = component "OIDC Client" "Executes PKCE S256 code exchange and refresh" "openid-client" "Component"
                app_session_store = component "Session Store" "Serializes server-side tokens as JSON" "Redis client" "Component"
            }

            staff_portal = container "Staff Portal" "Lender review and operations BFF" "Next.js App Router, TypeScript" "Container"
            redis_sessions = container "Redis Sessions" "Stores opaque BFF session records" "Redis" "Database"
            keycloak = container "Keycloak" "Issues OIDC tokens across customers and staff realms" "Keycloak" "Container"
            loan_api = container "Loan API" "Authorizes and persists loan case actions" "Python" "Container"
            postgres_db = container "PostgreSQL" "Operational transaction database for cases and decisions" "PostgreSQL" "Database"
            debezium = container "Debezium" "Captures committed PostgreSQL changes to Kafka" "Debezium CDC" "Container"
            kafka = container "Kafka" "Event bus for CDC, feature readiness, scoring, and dead letters" "Apache Kafka" "Queue"
            flink_jobs = container "Flink Jobs" "Derives application and bureau aggregation features" "Apache Flink" "Container"
            bureau_worker = container "Bureau Worker" "Fetches external history for bureau aggregation" "Python" "Container"
            warehouse_worker = container "Warehouse Worker" "Looks up internal history in ClickHouse" "Python" "Container"
            feast_materializer = container "Feast Materializer" "Consumes feature groups, tracks readiness, and flushes to Redis" "Python, Feast" "Container"
            feast_redis = container "Feast Redis" "Online feature store and Lua readiness coordinator" "Redis, Lua" "Database"
            knative_sequence = container "Knative Sequence" "Delivers readiness events and publishes CloudEvent replies" "Knative Eventing" "Container"

            scoring_service = container "Scoring Service" "Preprocesses features, runs champion/challenger inference, and applies policy" "FastAPI, Python" "Container" {
                scoring_app = component "Scoring App" "Exposes /v1/score-by-id and builds CloudEvent replies" "FastAPI" "Component"
                scoring_engine = component "Scoring Engine" "Orchestrates feature retrieval, preprocessing, inference, and policy" "Python" "Component"
                model_registry = component "Model Registry" "Resolves and caches active model bundles" "Python" "Component"
                routing_watcher = component "Routing Watcher" "Polls mounted routing.json for active versions" "Python" "Component"
                bundle_store = component "S3 Bundle Store" "Loads versioned model bundles from object storage" "S3 / MinIO" "Component"
                feast_source = component "Feast Feature Source" "Reads online features from Feast registry and Redis" "Feast" "Component"
                triton_scorer = component "Triton Scorer" "Sends gRPC inference requests to Triton" "gRPC" "Component"
            }

            triton = container "Triton" "Executes model inference for requested versions" "Triton Inference Server" "Container"
            object_store = container "Object Store" "Stores versioned model bundles" "MinIO / S3" "Database"
            decision_recorder = container "Decision Recorder" "Consumes scores, timeouts, and dead letters to persist outcomes" "Python" "Container"
            clickhouse = container "ClickHouse" "Analytical warehouse and reporting marts" "ClickHouse" "Database"
            airflow = container "Airflow" "Orchestrates BI publication and retraining gate DAGs" "Apache Airflow" "Container"
            dbt = container "dbt" "Builds and validates analytical marts" "dbt" "Container"
            superset = container "Superset" "Visualizes ClickHouse marts and operational views" "Apache Superset" "Container"
            mlflow = container "MLflow" "Registers training artifacts, metrics, and lineage" "MLflow" "Container"
            kubeflow = container "Kubeflow" "Runs training and candidate model pipelines" "Kubeflow Pipelines" "Container"
            promoter = container "Promoter" "Reconciles desired versions, checks Triton, and writes routing" "Python" "Container"
            monitoring_job = container "Monitoring Job" "Reads decision and feature evidence to publish model reports" "Python" "Container"
        }

        external_bureau = softwareSystem "External Bureau" "External credit history source" "External System"

        applicant -> applicant_portal "Submits loan applications" "HTTPS"
        staff -> staff_portal "Reviews cases and operations" "HTTPS"
        applicant -> keycloak "Authenticates in customers realm" "OIDC"
        staff -> keycloak "Authenticates in staff realm" "OIDC"

        applicant_portal -> keycloak "Exchanges authorization code for tokens" "OIDC"
        staff_portal -> keycloak "Exchanges authorization code for tokens" "OIDC"
        applicant_portal -> redis_sessions "Stores and reads session state" "Redis"
        staff_portal -> redis_sessions "Stores and reads session state" "Redis"
        applicant_portal -> loan_api "Sends case actions with bearer token" "HTTP"
        staff_portal -> loan_api "Sends case actions with bearer token" "HTTP"
        loan_api -> postgres_db "Reads and commits case data" "SQL"

        debezium -> postgres_db "Reads committed changes" "CDC"
        debezium -> kafka "Publishes CDC events" "Kafka"
        kafka -> flink_jobs "Delivers CDC events" "Kafka"
        kafka -> feast_materializer "Delivers feature groups" "Kafka"
        bureau_worker -> external_bureau "Fetches external history" "HTTPS"
        warehouse_worker -> clickhouse "Looks up internal history" "SQL"
        feast_materializer -> feast_redis "Flushes online values and runs readiness Lua scripts" "Redis"
        feast_materializer -> kafka "Publishes ready and timeout events" "Kafka"

        kafka -> knative_sequence "Delivers readiness events via KafkaSource" "CloudEvents"
        knative_sequence -> scoring_service "Invokes /v1/score-by-id" "HTTP / CloudEvents"
        knative_sequence -> kafka "Publishes scoring reply and dead letters via KafkaSink" "Kafka"
        scoring_service -> feast_redis "Reads online features" "Redis"
        scoring_service -> object_store "Loads model bundles" "S3"
        scoring_service -> triton "Runs model inference" "gRPC"
        kafka -> decision_recorder "Delivers scores, timeouts, and dead letters" "Kafka"
        decision_recorder -> postgres_db "Persists automated decisions" "SQL"

        airflow -> dbt "Triggers mart build and validation" "CLI / Python"
        dbt -> clickhouse "Builds analytical marts" "SQL"
        superset -> clickhouse "Queries reporting marts" "SQL"
        kubeflow -> mlflow "Registers artifacts, metrics, and lineage" "HTTP"
        promoter -> mlflow "Reads desired model versions" "HTTP"
        promoter -> triton "Checks model version readiness" "gRPC / HTTP"
        airflow -> kubeflow "Submits deduplicated candidate runs" "HTTP"
        airflow -> postgres_db "Uses advisory lock for retraining deduplication" "SQL"

        applicant -> app_auth_routes "Initiates authentication" "HTTPS"
        app_auth_routes -> app_oidc_client "Starts login and exchanges code" "TypeScript"
        app_auth_routes -> app_session_store "Reads and writes sessions" "TypeScript"
        app_oidc_client -> keycloak "Exchanges code and refreshes tokens" "OIDC"
        app_session_store -> redis_sessions "Stores JSON session records" "Redis"

        scoring_app -> scoring_engine "Calls decide_by_id" "Python"
        scoring_engine -> model_registry "Resolves champion and challenger bundles" "Python"
        scoring_engine -> feast_source "Fetches online feature row" "Python"
        scoring_engine -> triton_scorer "Invokes model inference" "Python"
        model_registry -> routing_watcher "Reads active version routing" "Python"
        model_registry -> bundle_store "Fetches uncached bundles" "Python"
        bundle_store -> object_store "Downloads model bundle artifacts" "S3"
        feast_source -> feast_redis "Queries online feature values" "Redis"
        triton_scorer -> triton "Executes inference request" "gRPC"
    }

    views {
        systemContext credit_platform "SystemContext" {
            include *
            autoLayout tb 160 95
        }

        container credit_platform "Containers" {
            include *
            autoLayout tb 160 95
        }

        component applicant_portal "ApplicantPortalComponents" {
            include *
            autoLayout tb 160 95
        }

        component scoring_service "ScoringServiceComponents" {
            include *
            autoLayout tb 160 95
        }

        dynamic credit_platform "IntakeToDecisionFlow" "Sign-in, case submission, streaming readiness, scoring, and decision recording" {
            applicant -> applicant_portal "Starts sign-in and submits case"
            applicant_portal -> keycloak "Exchanges OIDC code for tokens"
            applicant_portal -> redis_sessions "Stores server-side session"
            applicant_portal -> loan_api "Sends case action with bearer token"
            loan_api -> postgres_db "Commits case transaction"
            debezium -> postgres_db "Reads committed change"
            debezium -> kafka "Publishes CDC event"
            kafka -> feast_materializer "Delivers feature groups"
            feast_materializer -> feast_redis "Writes features and claims readiness"
            feast_materializer -> kafka "Publishes ready event"
            kafka -> knative_sequence "Delivers ready event"
            knative_sequence -> scoring_service "Invokes /v1/score-by-id"
            scoring_service -> triton "Executes model inference"
            knative_sequence -> kafka "Publishes scoring outcome"
            kafka -> decision_recorder "Delivers decision event"
            decision_recorder -> postgres_db "Persists automated decision"
            autoLayout tb 160 95
        }

        styles {
            element "Person" {
                shape Person
                background "#08427b"
                color "#ffffff"
            }
            element "Software System" {
                background "#1168bd"
                color "#ffffff"
            }
            element "External System" {
                background "#999999"
                color "#ffffff"
            }
            element "Container" {
                background "#438dd5"
                color "#ffffff"
            }
            element "Database" {
                shape Cylinder
                background "#2f6690"
                color "#ffffff"
            }
            element "Queue" {
                shape Pipe
                background "#3a7ca5"
                color "#ffffff"
            }
            element "Component" {
                background "#85bbf0"
                color "#000000"
            }
        }
    }
}
