import logging
import os
import sqlite3
import time
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import Response
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
from datetime import datetime, timezone
from decimal import Decimal

from messaging.publisher import publish_order_created
from models.order import OrderCreate, OrderResponse, OrderStatus
from monitoring.metrics import (
    order_request_duration_seconds,
    order_requests_total,
    orders_initiated_total,
)
from storage import get_order as load_order, save_order


app = FastAPI(title="TicketMEI Order Service")

logger = logging.getLogger(__name__)
MAX_TICKETS_PER_ORDER = int(os.getenv("MAX_TICKETS_PER_ORDER", "10"))
TICKET_PRICE_EUR = Decimal(os.getenv("TICKET_PRICE_EUR", "10.00"))


@app.get("/")
def home():
    return {"message": "TicketMEI Order Service is running"}


@app.post(
    "/orders",
    response_model=OrderResponse,
    status_code=status.HTTP_202_ACCEPTED
)
async def create_order(order: OrderCreate):

    if order.quantity > MAX_TICKETS_PER_ORDER:
        raise HTTPException(
            status_code=422,
            detail=f"Maximum {MAX_TICKETS_PER_ORDER} tickets per order"
        )

    order_id = uuid4()

    new_order = OrderResponse(
    order_id=order_id,
    customer_id=order.customer_id or uuid4(),
    event_id=order.event_id,
    quantity=order.quantity,
    email=order.email,
    created_at=datetime.now(timezone.utc),
    total_amount=TICKET_PRICE_EUR * order.quantity,
    status=OrderStatus.PENDING
)

    try:
        save_order(new_order)
    except (OSError, sqlite3.Error):
        logger.exception("Failed to persist order before publishing")
        raise HTTPException(
            status_code=503,
            detail="Order storage unavailable"
        )

    # Publicar o evento no RabbitMQ
    try:
        await publish_order_created(new_order)

    except Exception:
        logger.exception("Failed to publish OrderCreated")

        new_order.status = OrderStatus.FAILED
        try:
            save_order(new_order)
        except (OSError, sqlite3.Error):
            logger.exception("Failed to persist failed order")
            raise HTTPException(
                status_code=503,
                detail="Order storage unavailable"
            )

        orders_initiated_total.labels(
            status=new_order.status.value
        ).inc()

        raise HTTPException(
            status_code=503,
            detail="Message broker unavailable"
        )

    orders_initiated_total.labels(
        status=new_order.status.value
    ).inc()

    return new_order


@app.get("/orders/{order_id}", response_model=OrderResponse)
def get_order(order_id: UUID):
    try:
        order = load_order(order_id)
    except (OSError, sqlite3.Error):
        logger.exception("Failed to read order from storage")
        raise HTTPException(
            status_code=503,
            detail="Order storage unavailable"
        )

    if order is None:
        raise HTTPException(
            status_code=404,
            detail="Order not found"
        )

    return order


@app.get("/metrics")
def metrics():
    return Response(
        content=generate_latest(),
        media_type=CONTENT_TYPE_LATEST
    )

@app.middleware("http")
async def collect_http_metrics(request: Request, call_next):
    start_time = time.perf_counter()
    http_status = 500

    try:
        response = await call_next(request)
        http_status = response.status_code
        return response
    finally:
        duration = time.perf_counter() - start_time
        route = request.scope.get("route")
        endpoint = route.path if route else "unmatched"

        order_request_duration_seconds.labels(
            endpoint=endpoint
        ).observe(duration)
        order_requests_total.labels(
            method=request.method,
            endpoint=endpoint,
            http_status=str(http_status),
        ).inc()
