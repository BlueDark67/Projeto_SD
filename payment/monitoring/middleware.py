from time import perf_counter

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from monitoring.metrics import PaymentMetrics


class PaymentMetricsMiddleware:
    def __init__(self, app: ASGIApp, metrics: PaymentMetrics):
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or scope["path"] != "/payments"
        ):
            await self.app(scope, receive, send)
            return

        start_time = perf_counter()
        started = False

        async def send_with_metrics(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start" and not started:
                started = True
                self.metrics.record_response(message["status"], perf_counter() - start_time)
            await send(message)

        try:
            await self.app(scope, receive, send_with_metrics)
        except Exception:
            # ServerErrorMiddleware, outside this middleware, produces the 500.
            # CancelledError is a BaseException and is deliberately not counted.
            if not started:
                self.metrics.record_response(500, perf_counter() - start_time)
            raise
