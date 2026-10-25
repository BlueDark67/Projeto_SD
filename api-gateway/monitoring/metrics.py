from prometheus_client import Counter, Histogram

gateway_requests_total = Counter(
    "gateway_requests_total",
    "Total HTTP requests received by the API Gateway",
    ["method", "endpoint", "http_status"]
)

gateway_request_duration_seconds = Histogram(
    "gateway_request_duration_seconds",
    "HTTP request duration in seconds",
    ["endpoint"]
)