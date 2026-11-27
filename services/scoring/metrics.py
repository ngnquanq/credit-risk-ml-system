"""Prometheus metrics, served at /metrics."""

from prometheus_client import Counter, Histogram

REQUESTS = Counter(
    "scoring_requests_total", "Scoring requests by outcome (decided, unavailable, invalid)", ["outcome"]
)
TRITON_LATENCY = Histogram(
    "scoring_triton_latency_seconds",
    "Triton inference latency by role (champion, shadow)",
    ["role"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1.0),
)
TRITON_ERRORS = Counter("scoring_triton_errors_total", "Failed Triton calls by role and cause", ["role", "cause"])
FEATURE_MISSING = Counter(
    "scoring_feature_missing_total",
    "Model inputs with no online value at scoring time (online/offline skew signal)",
    ["feature"],
)
UNAVAILABLE = Counter(
    "scoring_unavailable_decisions_total", "Decisions sent to manual review because no score was produced", ["cause"]
)
BUNDLE_REJECTED = Counter("scoring_bundle_rejected_total", "Bundles that failed verification", ["reason"])
