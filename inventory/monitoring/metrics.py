from prometheus_client import CollectorRegistry, Counter, Histogram
from prometheus_client.core import GaugeMetricFamily


DURATION_BUCKETS = (
    0.005, 0.01, 0.025, 0.05, 0.075, 0.1,
    0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10, float("inf"),
)


class InventoryMetrics:
    def __init__(self):
        self.repository = None
        self.registry = CollectorRegistry()
        self.requests = Counter(
            "inventory_requests_total",
            "Total HTTP requests by method, route and response status",
            ["method", "route", "http_status"],
            registry=self.registry,
        )
        self.duration = Histogram(
            "inventory_request_duration_seconds",
            "HTTP request duration until response headers in seconds",
            ["method", "route"],
            buckets=DURATION_BUCKETS,
            registry=self.registry,
        )
        self.registry.register(self)

    def collect(self):
        # Lido da base em cada scrape: nunca fica desatualizado, nem apos reinicio.
        gauge = GaugeMetricFamily(
            "inventory_available_tickets", "Tickets still available per event",
            labels=["event_id"],
        )
        if self.repository is not None:
            for stock in self.repository.list_stock():
                gauge.add_metric([str(stock.event_id)], stock.available_tickets)
        yield gauge

    def record_response(self, method: str, route: str, status: int, duration_seconds: float) -> None:
        self.requests.labels(method=method, route=route, http_status=str(status)).inc()
        self.duration.labels(method=method, route=route).observe(duration_seconds)
