from time import perf_counter

from fastapi import Request

from monitoring.metrics import (
    catalog_request_duration_seconds,
    catalog_requests_total,
)

async def collect_metrics(request: Request, call_next):
    start_time = perf_counter()
    status_code = 500

    try:
        response = await call_next(request)
        status_code = response.status_code
        return response
    finally:
        duration = perf_counter() - start_time

        route = request.scope.get("route")
        endpoint = getattr(route, "path", "unmatched")

        catalog_requests_total.labels(
            endpoint=endpoint,
            http_status=str(status_code),
        ).inc()

        catalog_request_duration_seconds.labels(
            endpoint=endpoint,
        ).observe(duration)