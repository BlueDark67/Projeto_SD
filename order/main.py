
import logging
import os
import sqlite3
import time

import asyncio
from contextlib import asynccontextmanager

from services.background_jobs import (
    outbox_recovery_worker,
)

from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

import httpx

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    generate_latest,
)

from clients.payment_service import (
    TemporaryPaymentError,
    process_payment,
)
from models.order import (
    OrderCreate,
    OrderResponse,
    OrderStatus,
)
from monitoring.metrics import (
    order_request_duration_seconds,
    order_requests_total,
    orders_initiated_total,
)
from clients.payment_client import close_payment_client
from messaging.publisher import close_publisher
from resilience.circuit_breaker import CircuitOpenError
from services.outbox_dispatcher import (
    dispatch_pending_outbox_events,
)
from storage import (
    confirm_order_with_outbox,
    get_order as load_order,
    get_pending_outbox_events,
    save_order,
)


@asynccontextmanager
async def lifespan(app: FastAPI):

    recovery_task = asyncio.create_task(
        outbox_recovery_worker()
    )

    try:
        yield

    finally:
        recovery_task.cancel()

        try:
            await recovery_task

        except asyncio.CancelledError:
            pass

        await close_publisher()
        await close_payment_client()


app = FastAPI(
    title="TicketMEI Order Service",
    lifespan=lifespan,
)

logger = logging.getLogger(__name__)

MAX_TICKETS_PER_ORDER = int(
    os.getenv("MAX_TICKETS_PER_ORDER", "10")
)

TICKET_PRICE_EUR = Decimal(
    os.getenv("TICKET_PRICE_EUR", "10.00")
)


def persist_order(order: OrderResponse) -> None:

    try:
        save_order(order)

    except (OSError, sqlite3.Error) as error:
        logger.exception("Failed to persist order")

        raise HTTPException(
            status_code=503,
            detail="Order storage unavailable",
        ) from error


def update_order_status(
    order: OrderResponse,
    new_status: OrderStatus,
) -> None:

    order.status = new_status
    persist_order(order)


def count_order(order: OrderResponse) -> None:

    orders_initiated_total.labels(
        status=order.status.value,
    ).inc()


def confirm_paid_order(
    order: OrderResponse,
) -> None:
    """
    Guarda CONFIRMED e OrderCreated
    numa única transação SQLite.
    """

    try:
        confirm_order_with_outbox(order)

    except (OSError, sqlite3.Error, ValueError) as error:

        logger.exception(
            "Failed to confirm paid order %s",
            order.order_id,
        )

        raise HTTPException(
            status_code=503,
            detail=(
                "Payment confirmed but "
                "order persistence failed"
            ),
        ) from error


async def publish_confirmed_order(
    order: OrderResponse,
) -> None:
    """
    Tenta publicar os eventos pendentes.

    Se o evento desta compra continuar
    pendente, devolve HTTP 503.
    """

    try:
        await dispatch_pending_outbox_events()

        pending_events = get_pending_outbox_events()

    except (OSError, sqlite3.Error) as error:

        logger.exception(
            "Failed to access outbox for order %s",
            order.order_id,
        )

        raise HTTPException(
            status_code=503,
            detail=(
                "Payment confirmed but "
                "message publication failed"
            ),
        ) from error

    event_pending = any(
        event["order_id"] == str(order.order_id)
        and event["event_type"] == "OrderCreated"
        for event in pending_events
    )

    if event_pending:

        logger.warning(
            "OrderCreated remains pending for %s",
            order.order_id,
        )

        raise HTTPException(
            status_code=503,
            detail=(
                "Payment confirmed but "
                "message publication failed"
            ),
        )


@app.get("/")
def home():

    return {
        "message": "TicketMEI Order Service is running"
    }


@app.post(
    "/orders",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_order(order: OrderCreate):

    if order.quantity > MAX_TICKETS_PER_ORDER:

        raise HTTPException(
            status_code=422,
            detail=(
                f"Maximum {MAX_TICKETS_PER_ORDER} "
                "tickets per order"
            ),
        )

    new_order = OrderResponse(
        order_id=uuid4(),
        customer_id=order.customer_id or uuid4(),
        event_id=order.event_id,
        quantity=order.quantity,
        email=order.email,
        created_at=datetime.now(timezone.utc),
        total_amount=TICKET_PRICE_EUR * order.quantity,
        status=OrderStatus.PENDING,
    )

    # Guardar a compra antes do pagamento.
    persist_order(new_order)

    try:
        payment_response = await process_payment(
            order_id=new_order.order_id,
            amount=new_order.total_amount,
        )

    except CircuitOpenError:

        logger.warning(
            "Circuit Breaker OPEN for order %s",
            new_order.order_id,
        )

        update_order_status(
            new_order,
            OrderStatus.FAILED,
        )

        count_order(new_order)

        return JSONResponse(
            status_code=503,
            content={
                "error": (
                    "Payment system unavailable, "
                    "try again later"
                )
            },
        )

    except (
        TemporaryPaymentError,
        httpx.RequestError,
        TimeoutError,
    ):

        logger.exception(
            "Payment result unknown for order %s",
            new_order.order_id,
        )

        # O pagamento pode ter sido aprovado.
        # Mantém PENDING para reconciliação.
        count_order(new_order)

        return JSONResponse(
            status_code=503,
            content={
                "error": "Payment result unknown",
                "order_id": str(new_order.order_id),
                "status": OrderStatus.PENDING.value,
            },
        )

    if payment_response.status_code not in (200, 201):

        logger.warning(
            "Payment rejected order %s: HTTP %s",
            new_order.order_id,
            payment_response.status_code,
        )

        if payment_response.status_code == 409:

            count_order(new_order)

            return JSONResponse(
                status_code=409,
                content={
                    "error": "Payment conflict",
                    "order_id": str(new_order.order_id),
                    "status": OrderStatus.PENDING.value,
                },
            )

        update_order_status(
            new_order,
            OrderStatus.FAILED,
        )

        count_order(new_order)

        raise HTTPException(
            status_code=502,
            detail="Payment was not approved",
        )

    # O Payment confirmou SUCCESS.
    # CONFIRMED + evento são guardados
    # atomicamente na base de dados.
    try:
        confirm_paid_order(new_order)

    except HTTPException:
        count_order(new_order)
        raise

    # A publicação é feita através do outbox.
    # Se falhar, o evento permanece pendente.
    try:
        await publish_confirmed_order(new_order)

    except HTTPException:
        count_order(new_order)
        raise

    count_order(new_order)

    return new_order


@app.get(
    "/orders/{order_id}",
    response_model=OrderResponse,
)
def get_order(order_id: UUID):

    try:
        order = load_order(order_id)

    except (OSError, sqlite3.Error) as error:

        logger.exception(
            "Failed to read order from storage"
        )

        raise HTTPException(
            status_code=503,
            detail="Order storage unavailable",
        ) from error

    if order is None:

        raise HTTPException(
            status_code=404,
            detail="Order not found",
        )

    return order


@app.get("/metrics")
def metrics():

    return Response(
        content=generate_latest(),
        media_type=CONTENT_TYPE_LATEST,
    )


@app.middleware("http")
async def collect_http_metrics(
    request: Request,
    call_next,
):

    start_time = time.perf_counter()
    http_status = 500

    try:
        response = await call_next(request)

        http_status = response.status_code

        return response

    finally:
        duration = time.perf_counter() - start_time

        route = request.scope.get("route")

        endpoint = (
            route.path if route else "unmatched"
        )

        order_request_duration_seconds.labels(
            endpoint=endpoint,
        ).observe(duration)

        order_requests_total.labels(
            method=request.method,
            endpoint=endpoint,
            http_status=str(http_status),
        ).inc()
