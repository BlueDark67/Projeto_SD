from prometheus_client import CollectorRegistry, Counter, Histogram


DURATION_BUCKETS = (
    0.005, 0.01, 0.025, 0.05, 0.075, 0.1,
    0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10,
    15, 30, 60, float("inf"),
)


class PaymentMetrics:
    def __init__(self):
        self.registry = CollectorRegistry()
        self.requests = Counter(
            "payment_requests_total",
            "Total HTTP POST /payments requests by response status",
            ["http_status"],
            registry=self.registry,
        )
        for status in ("200", "201", "409", "422", "500"):
            self.requests.labels(http_status=status)
        self.duration = Histogram(
            "payment_processing_duration_seconds",
            "HTTP POST /payments duration until response headers in seconds",
            buckets=DURATION_BUCKETS,
            registry=self.registry,
        )

    def record_response(self, status: int, duration_seconds: float) -> None:
        self.requests.labels(http_status=str(status)).inc()
        self.duration.observe(duration_seconds)
