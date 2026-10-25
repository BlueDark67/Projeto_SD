from prometheus_client import Counter, Histogram

catalog_requests_total = Counter(
    "catalog_requests_total",
    "Total HTTP requests received by the Catalog",
    ["endpoint", "http_status"],
)

catalog_request_duration_seconds = Histogram(
    "catalog_request_duration_seconds",
    "HTTP request duration in seconds",
    ["endpoint"],
)