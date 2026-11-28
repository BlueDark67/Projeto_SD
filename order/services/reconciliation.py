
import logging
import sqlite3

import httpx

from clients.payment_service import (
    TemporaryPaymentError,
    process_payment,
)
from models.order import OrderResponse, OrderStatus
from resilience.circuit_breaker import CircuitOpenError
from services.outbox_dispatcher import (
    dispatch_pending_outbox_events,
)
from storage import (
    confirm_order_with_outbox,
    get_orders_by_status,
    get_pending_outbox_events,
)


logger = logging.getLogger(__name__)


async def reconcile_order(
    order: OrderResponse,
) -> bool:
    """
    Tenta recuperar uma compra PENDING.

    Devolve True quando o pagamento está
    confirmado e o evento publicado.

    Devolve False se a recuperação
    ainda não estiver concluída.
    """

    if order.status != OrderStatus.PENDING:
        return False

    try:
        payment_response = await process_payment(
            order_id=order.order_id,
            amount=order.total_amount,
        )

    except (
        CircuitOpenError,
        TemporaryPaymentError,
        httpx.RequestError,
        TimeoutError,
    ):

        logger.warning(
            "Payment reconciliation unavailable for %s",
            order.order_id,
        )

        return False

    if payment_response.status_code not in (200, 201):
        return False

    # Payment confirmou SUCCESS.
    # Guardar CONFIRMED e OrderCreated
    # na mesma transação SQLite.
    try:
        confirm_order_with_outbox(order)

    except (OSError, sqlite3.Error, ValueError):

        logger.exception(
            "Failed to persist reconciliation for %s",
            order.order_id,
        )

        return False

    # Tentar publicar eventos pendentes.
    try:
        await dispatch_pending_outbox_events()

        pending_events = get_pending_outbox_events()

    except (OSError, sqlite3.Error):

        logger.exception(
            "Outbox unavailable for order %s",
            order.order_id,
        )

        return False

    event_pending = any(
        event["order_id"] == str(order.order_id)
        and event["event_type"] == "OrderCreated"
        for event in pending_events
    )

    if event_pending:

        logger.warning(
            "Order %s confirmed but publication pending",
            order.order_id,
        )

        return False

    logger.info(
        "Order %s successfully reconciled",
        order.order_id,
    )

    return True


async def reconcile_pending_orders() -> dict:
    """
    Percorre as compras pendentes e
    tenta reconciliar os pagamentos.
    """

    pending_orders = get_orders_by_status(
        OrderStatus.PENDING
    )

    reconciled = 0

    for order in pending_orders:

        if await reconcile_order(order):
            reconciled += 1

    remaining = len(
        get_orders_by_status(OrderStatus.PENDING)
    )

    return {
        "pending_found": len(pending_orders),
        "reconciled": reconciled,
        "remaining": remaining,
    }
