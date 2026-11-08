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
