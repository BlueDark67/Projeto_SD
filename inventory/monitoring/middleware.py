from time import perf_counter

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from monitoring.metrics import InventoryMetrics


class InventoryMetricsMiddleware:
    def __init__(self, app: ASGIApp, metrics: InventoryMetrics):
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in ("/metrics", "/livez", "/readyz"):
            await self.app(scope, receive, send)
            return

        start_time = perf_counter()
        started = False

        def record(status: int) -> None:
            # Route template, not the path, to avoid one series per event.
            route = getattr(scope.get("route"), "path", "unmatched")
            self.metrics.record_response(
                scope["method"], route, status, perf_counter() - start_time,
            )

        async def send_with_metrics(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start" and not started:
                started = True
                record(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_with_metrics)
        except Exception:
            if not started:
                record(500)
            raise
