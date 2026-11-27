from prometheus_client import Counter, Histogram

orders_initiated_total = Counter(
    "orders_initiated",
    "Total number of initiated orders",
    ["status"]
)

order_requests_total = Counter(
    "order_requests_total",
    "Total HTTP requests received by the Order service",
    ["method", "endpoint", "http_status"]
)

order_request_duration_seconds = Histogram(
    "order_request_duration_seconds",
    "HTTP request duration in seconds",
    ["endpoint"]
)

from prometheus_client import Counter, Gauge


circuit_breaker_state = Gauge(
    "circuit_breaker_state",
    "Current Circuit Breaker state: 0=CLOSED, 1=OPEN, 2=HALF_OPEN",
)

circuit_breaker_fallbacks_total = Counter(
    "circuit_breaker_fallbacks_total",
    "Total Payment requests blocked by the Circuit Breaker",
)

payment_client_requests_total = Counter(
    "payment_client_requests_total",
    "Actual HTTP requests sent from Order to Payment",
    ["status"],
)