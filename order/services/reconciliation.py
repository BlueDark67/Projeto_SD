
import logging
import sqlite3

import httpx

from clients.payment_service import (
    TemporaryPaymentError,
    process_payment,
)

from models.order import (
    OrderResponse,
    OrderStatus,
)

from resilience.circuit_breaker import CircuitOpenError

from services.outbox_dispatcher import (
    dispatch_pending_outbox_events,
)

from services.saga_storage import get_saga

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
    Tenta recuperar uma encomenda PENDING
    criada pelo mecanismo antigo da Fase 1.

    As encomendas geridas pela Saga sao
    excluidas desta reconciliacao.

    Devolve True quando o pagamento esta
    confirmado e o evento publicado.

    Devolve False quando a recuperacao
    ainda nao esta concluida.
    """

    # --------------------------------------
    # 1. VERIFICAR ESTADO DA ORDER
    # --------------------------------------

    if order.status != OrderStatus.PENDING:
        return False

    # --------------------------------------
    # 2. PROTEGER ENCOMENDAS COM SAGA
    # --------------------------------------

    # A Saga controla as operacoes Inventory,
    # Payment e respetivas compensacoes.
    #
    # O mecanismo antigo nao pode processar
    # estas encomendas, pois poderia:
    #
    # - Executar novamente o Payment;
    # - Confirmar sem reserva de bilhetes;
    # - Ignorar compensacoes pendentes;
    # - Criar eventos OrderCreated indevidos.

    try:
        saga = get_saga(order.order_id)

    except (OSError, sqlite3.Error):

        logger.exception(
            "Failed to verify Saga for order %s",
            order.order_id,
        )

        # Por seguranca, nao processar quando
        # nao conseguimos verificar se existe Saga.
        return False

    if saga is not None:

        logger.info(
            "Skipping legacy reconciliation "
            "for Saga order %s (state=%s)",
            order.order_id,
            saga["state"],
        )

        return False

    # --------------------------------------
    # 3. PROCESSAR PAGAMENTO ANTIGO
    # --------------------------------------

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

    # Apenas respostas de sucesso podem
    # permitir a confirmacao da encomenda.
    if payment_response.status_code not in (200, 201):
        return False

    # Validar o corpo da resposta.
    # HTTP 200/201 por si so nao garante
    # que o pagamento tenha sido aprovado.

    try:
        payment_data = payment_response.json()

    except ValueError:

        logger.warning(
            "Invalid Payment response for order %s",
            order.order_id,
        )

        return False

    if (
        not isinstance(payment_data, dict)
        or payment_data.get("status") != "SUCCESS"
    ):

        logger.warning(
            "Payment not confirmed for order %s",
            order.order_id,
        )

        return False

    # --------------------------------------
    # 4. CONFIRMAR ORDER + OUTBOX
    # --------------------------------------

    try:
        confirm_order_with_outbox(order)

    except (OSError, sqlite3.Error, ValueError):

        logger.exception(
            "Failed to persist reconciliation for %s",
            order.order_id,
        )

        return False

    # --------------------------------------
    # 5. PUBLICAR EVENTO ORDERCREATED
    # --------------------------------------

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
    Percorre as encomendas PENDING.

    Apenas as encomendas sem Saga podem
    ser processadas por este mecanismo.

    As restantes ficam reservadas para
    a recuperacao especifica da Saga.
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
