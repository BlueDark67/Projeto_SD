import asyncio
import logging
import os
import sqlite3
import time

from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI, HTTPException, Request, status
from pydantic import BaseModel, Field
from fastapi.responses import JSONResponse, Response

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    generate_latest,
)

from clients.inventory_client import close_inventory_client
from clients.payment_client import close_payment_client
from messaging.publisher import close_publisher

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

from services.background_jobs import (
    outbox_recovery_worker,
)

from services.outbox_dispatcher import (
    dispatch_pending_outbox_events,
)

from services.saga_orchestrator import (
    InventoryCompensationPending,
    InventoryConflictError,
    InventoryReservationUnknown,
    InventoryStockError,
    PaymentRejected,
    PaymentUnavailable,
    PaymentResultUnknown,
    process_payment_for_saga,
    reserve_for_saga,
)

from services.saga_recovery import (
    saga_compensation_recovery_worker,
)

from services.saga_leases import saga_lease

from services.saga_storage import (
    create_order_with_saga,
)

from storage import (
    get_order as load_order,
    get_pending_outbox_events,
)


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Gere as tarefas automaticas do Order.

    Workers:
      - Outbox: publica eventos pendentes.
      - Saga: recupera compensacoes pendentes.
    """

    app.state.catalog = httpx.AsyncClient(
        base_url=os.getenv("CATALOG_URL", "http://localhost:8001"),
        timeout=5.0,
    )
    outbox_task = asyncio.create_task(
        outbox_recovery_worker(),
        name="outbox_recovery_worker",
    )

    saga_task = asyncio.create_task(
        saga_compensation_recovery_worker(),
        name="saga_compensation_recovery_worker",
    )

    logger.info("Order background workers started")

    try:
        yield

    finally:
        outbox_task.cancel()
        saga_task.cancel()

        results = await asyncio.gather(
            outbox_task,
            saga_task,
            return_exceptions=True,
        )

        for worker_name, result in zip(
            (
                "outbox_recovery_worker",
                "saga_compensation_recovery_worker",
            ),
            results,
        ):
            if isinstance(result, asyncio.CancelledError):
                continue

            if isinstance(result, BaseException):
                logger.error(
                    "Background worker %s failed: %r",
                    worker_name,
                    result,
                )

        await app.state.catalog.aclose()
        await close_publisher()
        await close_payment_client()
        await close_inventory_client()

        logger.info("Order background workers stopped")


app = FastAPI(
    title="TicketMEI Order Service",
    lifespan=lifespan,
)


# Limite por worker. Os pedidos em espera ainda nao possuem um lease
# nem consomem o timeout do pool HTTP do Inventory.
MAX_CONCURRENT_RESERVATIONS = int(os.getenv("MAX_CONCURRENT_RESERVATIONS", "16"))
if MAX_CONCURRENT_RESERVATIONS < 1:
    raise ValueError("MAX_CONCURRENT_RESERVATIONS must be positive")

app.state.reservation_slots = asyncio.Semaphore(MAX_CONCURRENT_RESERVATIONS)

MAX_TICKETS_PER_ORDER = int(
    os.getenv("MAX_TICKETS_PER_ORDER", "4")
)

class CatalogEvent(BaseModel):
    base_price: Decimal = Field(gt=0, max_digits=10, decimal_places=2)


async def get_ticket_price(event_id: int) -> Decimal:
    try:
        response = await app.state.catalog.get(f"/events/{event_id}")
        if response.status_code == 404:
            raise HTTPException(status_code=404, detail="Event not found")
        response.raise_for_status()
        return CatalogEvent.model_validate_json(response.content).base_price
    except httpx.HTTPError as error:
        raise HTTPException(status_code=503, detail="Catalog unavailable") from error
    except ValueError as error:
        raise HTTPException(status_code=502, detail="Invalid event price") from error


def count_order(order: OrderResponse) -> None:
    """
    Regista o estado da encomenda na metrica.
    """

    orders_initiated_total.labels(
        status=order.status.value,
    ).inc()


def error_response(
    status_code: int,
    message: str,
    order: OrderResponse,
) -> JSONResponse:
    """
    Resposta de erro que permite ao cliente
    consultar posteriormente a encomenda.
    """

    return JSONResponse(
        status_code=status_code,
        content={
            "error": message,
            "order_id": str(order.order_id),
            "status": order.status.value,
        },
    )


async def publish_confirmed_order(
    order: OrderResponse,
) -> None:
    """
    Tenta publicar OrderCreated atraves do Outbox.

    A encomenda ja esta confirmada em SQLite.

    Se a publicacao falhar, o evento continua
    pendente para o worker do Outbox.
    """

    try:
        await dispatch_pending_outbox_events()

        pending_events = get_pending_outbox_events()

    except (OSError, sqlite3.Error) as error:
        logger.exception(
            "Outbox unavailable for order %s",
            order.order_id,
        )

        raise HTTPException(
            status_code=503,
            detail=(
                "Order confirmed but message "
                "publication is pending"
            ),
        ) from error

    event_pending = any(
        event["order_id"] == str(order.order_id)
        and event["event_type"] == "OrderCreated"
        for event in pending_events
    )

    if event_pending:
        logger.warning(
            "OrderCreated still pending for %s",
            order.order_id,
        )

        raise HTTPException(
            status_code=503,
            detail=(
                "Order confirmed but message "
                "publication is pending"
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
    """
    Cria uma encomenda utilizando Saga Orchestration.

    1. Criar Order + Saga atomicamente.
    2. Reservar bilhetes.
    3. Executar pagamento.
    4. Confirmar Order + Saga + Outbox.
    5. Publicar OrderCreated.

    Falhas definitivas:
      - Finalizar ou compensar.

    Resultados incertos:
      - Manter PENDING para reconciliacao.
    """

    if order.quantity > MAX_TICKETS_PER_ORDER:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Maximum {MAX_TICKETS_PER_ORDER} "
                "tickets per order"
            ),
        )

    # Manter o lease durante o pagamento sem ocupar uma vaga de reserva.
    async with AsyncExitStack() as leases:
        async with app.state.reservation_slots:
            price = await get_ticket_price(order.event_id)
            new_order = OrderResponse(
                order_id=uuid4(),
                customer_id=order.customer_id or uuid4(),
                event_id=order.event_id,
                quantity=order.quantity,
                email=order.email,
                created_at=datetime.now(timezone.utc),
                total_amount=price * order.quantity,
                status=OrderStatus.PENDING,
            )

            # ----------------------------------
            # ETAPA 1: ORDER + SAGA
            # ----------------------------------

            try:
                create_order_with_saga(new_order)

            except (OSError, sqlite3.Error, ValueError) as error:
                logger.exception(
                    "Failed to create Order and Saga"
                )

                raise HTTPException(
                    status_code=503,
                    detail="Order storage unavailable",
                ) from error

            await leases.enter_async_context(saga_lease(new_order.order_id))
            # ----------------------------------
            # ETAPA 2: INVENTORY RESERVE
            # ----------------------------------

            try:
                await reserve_for_saga(new_order)

            except InventoryStockError:
                logger.info(
                    "Insufficient inventory for order %s",
                    new_order.order_id,
                )

                count_order(new_order)

                return error_response(
                    409,
                    "Insufficient stock",
                    new_order,
                )

            except InventoryConflictError as error:
                logger.warning(
                    "Inventory conflict for order %s: %s",
                    new_order.order_id,
                    error,
                )

                count_order(new_order)

                # EVENT_NOT_FOUND termina definitivamente
                # a encomenda no orquestrador.
                if str(error) == "Event not found in Inventory":
                    return error_response(
                        404,
                        "Event not found",
                        new_order,
                    )

                # Um conflito de ID pode necessitar
                # de reconciliacao antes de abortar.
                return error_response(
                    503,
                    "Inventory reservation requires reconciliation",
                    new_order,
                )

            except InventoryReservationUnknown:
                logger.warning(
                    "Inventory reservation result unknown for %s",
                    new_order.order_id,
                )

                count_order(new_order)

                return error_response(
                    503,
                    "Inventory reservation result unknown",
                    new_order,
                )

        # ----------------------------------
        # ETAPA 3: PAYMENT
        # ----------------------------------

        try:
            await process_payment_for_saga(new_order)

        except PaymentResultUnknown:
            logger.warning(
                "Payment result unknown for order %s",
                new_order.order_id,
            )

            # Nao cancelar nem libertar bilhetes:
            # o pagamento pode ter sido aprovado.
            count_order(new_order)

            return error_response(
                503,
                "Payment result unknown",
                new_order,
            )

        except InventoryCompensationPending:
            logger.warning(
                "Compensation pending for order %s",
                new_order.order_id,
            )

            count_order(new_order)

            return error_response(
                503,
                "Inventory compensation pending",
                new_order,
            )

        except PaymentUnavailable:
            logger.warning(
                "Payment circuit open for order %s",
                new_order.order_id,
            )

            count_order(new_order)

            # Payload exato do enunciado.
            return JSONResponse(
                status_code=503,
                content={
                    "error": (
                        "Payment system unavailable, "
                        "try again later"
                    ),
                },
            )

        except PaymentRejected:
            logger.info(
                "Payment rejected for order %s",
                new_order.order_id,
            )

            # A compensacao ja foi confirmada.
            count_order(new_order)

            return error_response(
                502,
                "Payment rejected",
                new_order,
            )

        # ----------------------------------
        # ETAPA 4: OUTBOX
        # ----------------------------------

        # Neste ponto, process_payment_for_saga
        # ja confirmou atomicamente:
        #
        #   Order = CONFIRMED
        #   Saga = COMPLETED
        #   Outbox = OrderCreated pendente

        try:
            await publish_confirmed_order(new_order)

        except HTTPException:
            # A encomenda permanece CONFIRMED.
            # O worker do Outbox pode publicar depois.
            count_order(new_order)
            raise

        # ----------------------------------
        # ETAPA 5: RESULTADO FINAL
        # ----------------------------------

        count_order(new_order)

        logger.info(
            "Order %s successfully confirmed",
            new_order.order_id,
        )

        return new_order


@app.get(
    "/orders/{order_id}",
    response_model=OrderResponse,
)
def get_order(order_id: UUID):
    """
    Consulta o estado persistido da encomenda.
    """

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
