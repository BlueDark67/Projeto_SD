import time
import os
from contextlib import asynccontextmanager

import httpx
from redis.asyncio import Redis
from fastapi import FastAPI, Request
from fastapi.responses import Response
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST

from controllers.events_controller import router as events_router
from controllers.orders_controller import router as orders_router
from services.catalog_service import CatalogService
from monitoring.metrics import (
    gateway_requests_total,
    gateway_request_duration_seconds
)

@asynccontextmanager
async def lifespan(app: FastAPI):

    app.state.redis = Redis.from_url(
        os.getenv(
            "REDIS_URL",
            "redis://redis:6379/0"
        ),
        decode_responses=True
    )

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            app.state.http = client
            app.state.catalog = CatalogService(client)
            yield

    finally:
        await app.state.redis.aclose()


app = FastAPI(
    title="TicketMEI API Gateway",
    lifespan=lifespan
)

app.include_router(events_router)
app.include_router(orders_router) 


@app.middleware("http")
async def collect_metrics(request: Request, call_next):
    start_time = time.perf_counter()

    try:
        response = await call_next(request)
    except Exception:
        response = Response(status_code=500)
        raise
    finally:
        duration = time.perf_counter() - start_time
        endpoint = request.scope.get("route")
        endpoint = endpoint.path if endpoint else request.url.path

        gateway_request_duration_seconds.labels(
            endpoint=endpoint
        ).observe(duration)

        gateway_requests_total.labels(
            method=request.method,
            endpoint=endpoint,
            http_status=str(
                response.status_code if "response" in locals() else 500
            )
        ).inc()

    return response


@app.get("/")
def home():
    return {"message": "TicketMEI API Gateway is running, test"}


@app.get("/metrics")
def metrics():
    return Response(
        content=generate_latest(),
        media_type=CONTENT_TYPE_LATEST
    )

# TEST
