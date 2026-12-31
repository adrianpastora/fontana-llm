"""Prometheus metrics. Exposed at /metrics."""
from __future__ import annotations

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

# HTTP-level
http_requests_total = Counter(
    "freeai_http_requests_total",
    "HTTP requests received by Fontana",
    ["method", "path", "status"],
)
http_request_duration_seconds = Histogram(
    "freeai_http_request_duration_seconds",
    "HTTP request latency",
    ["method", "path"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30),
)

# Provider-level
provider_calls_total = Counter(
    "freeai_provider_calls_total",
    "Calls dispatched to a provider",
    ["provider", "outcome"],  # outcome: success | server_error | rate_limited | auth | network | client_error | parsing | empty_response | content_filtered | model_unavailable | quota_exhausted | deadline | unknown
)

provider_circuit_breaker_trips_total = Counter(
    "freeai_provider_circuit_breaker_trips_total",
    "Times a provider crossed the failure threshold and entered cooldown",
    ["provider"],
)
provider_model_unavailable_total = Counter(
    "freeai_provider_model_unavailable_total",
    "Calls where the provider reported the model as retired/unknown — "
    "a non-zero rate means app/providers/catalog.py needs an update",
    ["provider", "model"],
)
provider_model_cooldowns_total = Counter(
    "freeai_provider_model_cooldowns_total",
    "Times a model (or a whole provider key) was put on cool-down -- "
    "reason: unavailable | rate_limited | quota | headers",
    ["provider", "reason"],
)
provider_call_duration_seconds = Histogram(
    "freeai_provider_call_duration_seconds",
    "Provider call latency",
    ["provider"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60),
)

# Orchestrator-level
orchestrator_fallbacks_total = Counter(
    "freeai_orchestrator_fallbacks_total",
    "Number of times the orchestrator had to fall back to a different provider",
    ["from_provider", "to_provider"],
)

# Decision (System One) traffic
decision_requests_total = Counter(
    "freeai_decision_requests_total",
    "Decision route attempts and their outcome",
    ["provider", "model", "outcome"],  # outcome: success | <ErrorKind> | skipped_capability | skipped_quota | skipped_budget
)
decision_fallbacks_total = Counter(
    "freeai_decision_fallbacks_total",
    "Answers served by a different model than the reference one",
    ["reference_model", "candidate_model"],
)
decision_conversions_total = Counter(
    "freeai_decision_conversions_total",
    "Answers converted through a calibration map",
)
decision_jobs_queued = Gauge(
    "freeai_decision_jobs_queued", "Decision jobs waiting in the queue")
decision_jobs_dead = Gauge(
    "freeai_decision_jobs_dead", "Decision jobs that exhausted their attempts")
decision_oldest_job_age_seconds = Gauge(
    "freeai_decision_oldest_job_age_seconds",
    "Age of the oldest decision job that is due to run")


purge_rows_total = Counter(
    "freeai_purged_rows_total",
    "Rows purged by the periodic cleanup job",
    ["table"],
)


def render_latest() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST
