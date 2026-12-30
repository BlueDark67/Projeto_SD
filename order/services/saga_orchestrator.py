import logging

import httpx

from clients.inventory_client import (
    release_inventory,
    reserve_inventory,
)
from clients.payment_client import cancel_payment
from clients.payment_service import (
    PaymentFailedError,
    TemporaryPaymentError,
    process_payment,
)
from models.order import OrderResponse, OrderStatus
from monitoring.metrics import saga_compensations_executed_total
from resilience.circuit_breaker import CircuitOpenError
from services.saga_storage import (
    SagaState,
    abort_compensated_saga,
    abort_saga_without_reservation,
    complete_saga_with_outbox,
    get_saga,
    transition_saga,
)


logger = logging.getLogger(__name__)


class InventoryStockError(Exception):
    """Nao existem bilhetes suficientes."""


class InventoryConflictError(Exception):
    """Reserva recusada pelo Inventory."""


class InventoryReservationUnknown(Exception):
    """Resultado da reserva desconhecido."""


class InventoryCompensationPending(Exception):
    """Libertacao da reserva ainda nao confirmada."""


class PaymentResultUnknown(Exception):
    """Resultado do pagamento desconhecido."""


class PaymentRejected(Exception):
    """Pagamento definitivamente recusado."""


class PaymentUnavailable(Exception):
    """Circuito aberto: o Payment nao foi chamado."""


def _inventory_error_code(
    response: httpx.Response,
) -> str | None:
    try:
        body = response.json()
    except (ValueError, AttributeError):
        return None

    if not isinstance(body, dict):
        return None

    detail = body.get("detail", {})

    if isinstance(detail, dict):
        return detail.get("code")

    return None


async def reserve_for_saga(
    order: OrderResponse,
    wait_for_stock=None,
) -> None:
    """
    Reserva bilhetes no Inventory.

    Sucesso:
        Saga -> RESERVED

    Recusa definitiva:
        Saga -> ABORTED
        Order -> FAILED

    Resultado incerto:
        Saga -> RESERVATION_UNKNOWN

    Sem stock, repetir com o mesmo order_id apenas se uma reserva terminar
    dentro do prazo de espera.

    Nunca processa o pagamento.
    """

    saga = get_saga(order.order_id)

    if saga is None:
        raise ValueError(
            "Saga must be created before inventory reservation"
        )

    current_state = SagaState(saga["state"])

    if current_state == SagaState.RESERVED:
        return

    if current_state not in (
        SagaState.RESERVE_PENDING,
        SagaState.RESERVATION_UNKNOWN,
    ):
        raise ValueError(
            f"Cannot reserve inventory in state "
            f"{current_state.value}"
        )

    try:
        while True:
            response = await reserve_inventory(
                order_id=order.order_id,
                event_id=order.event_id,
                quantity=order.quantity,
            )
            if (response.status_code != 409
                    or _inventory_error_code(response) != "INSUFFICIENT_STOCK"
                    or wait_for_stock is None
                    or not await wait_for_stock()):
                break

    except httpx.RequestError as error:
        logger.warning(
            "Inventory reservation unknown for %s: %s",
            order.order_id,
            error,
        )

        if current_state == SagaState.RESERVE_PENDING:
            transition_saga(
                order.order_id,
                SagaState.RESERVE_PENDING,
                SagaState.RESERVATION_UNKNOWN,
                str(error),
            )

        raise InventoryReservationUnknown(
            "Inventory reservation result unknown"
        ) from error

    if response.status_code == 200:
        try:
            body = response.json()
        except ValueError:
            body = None

        if (
            not isinstance(body, dict)
            or body.get("status") != "RESERVED"
            or body.get("order_id") != str(order.order_id)
            or body.get("event_id") != order.event_id
            or body.get("quantity") != order.quantity
        ):
            if current_state == SagaState.RESERVE_PENDING:
                transition_saga(
                    order.order_id,
                    SagaState.RESERVE_PENDING,
                    SagaState.RESERVATION_UNKNOWN,
                    "Unexpected Inventory response",
                )

            raise InventoryReservationUnknown(
                "Unexpected Inventory reservation response"
            )

        transition_saga(
            order.order_id,
            current_state,
            SagaState.RESERVED,
        )

        logger.info(
            "Inventory reserved for order %s",
            order.order_id,
        )
        return

    error_code = _inventory_error_code(response)

    if (
        response.status_code == 409
        and error_code == "INSUFFICIENT_STOCK"
    ):
        abort_saga_without_reservation(
            order.order_id,
            current_state,
            "Insufficient stock",
        )

        order.status = OrderStatus.FAILED

        raise InventoryStockError(
            "Not enough tickets available"
        )

    if (
        response.status_code == 404
        and error_code == "EVENT_NOT_FOUND"
    ):
        abort_saga_without_reservation(
            order.order_id,
            current_state,
            "Event not found",
        )

        order.status = OrderStatus.FAILED

        raise InventoryConflictError(
            "Event not found in Inventory"
        )

    if (
        response.status_code == 409
        and error_code == "ORDER_RELEASED"
    ):
        abort_saga_without_reservation(
            order.order_id,
            current_state,
            "ORDER_RELEASED",
        )

        order.status = OrderStatus.FAILED

        raise InventoryConflictError(
            "ORDER_RELEASED"
        )

    if (
        response.status_code == 409
        and error_code == "ORDER_ID_CONFLICT"
    ):
        if current_state == SagaState.RESERVE_PENDING:
            transition_saga(
                order.order_id,
                SagaState.RESERVE_PENDING,
                SagaState.RESERVATION_UNKNOWN,
                "ORDER_ID_CONFLICT",
            )

        raise InventoryConflictError(
            "ORDER_ID_CONFLICT requires reconciliation"
        )

    if current_state == SagaState.RESERVE_PENDING:
        transition_saga(
            order.order_id,
            SagaState.RESERVE_PENDING,
            SagaState.RESERVATION_UNKNOWN,
            f"Inventory HTTP {response.status_code}",
        )

    raise InventoryReservationUnknown(
        f"Inventory returned HTTP {response.status_code}"
    )


async def compensate_saga(
    order: OrderResponse,
) -> None:
    """
    Tenta libertar uma reserva no Inventory.

    Regista o resultado da tentativa no Prometheus.

    Se a libertacao for confirmada:
        Saga -> ABORTED
        Order -> FAILED

    Se a libertacao nao for confirmada:
        Saga permanece COMPENSATION_PENDING
    """

    saga = get_saga(order.order_id)

    if saga is None:
        raise ValueError("Saga not found")

    current_state = SagaState(saga["state"])

    if current_state == SagaState.ABORTED:
        return

    if current_state != SagaState.COMPENSATION_PENDING:
        raise ValueError(
            f"Cannot compensate saga in state "
            f"{current_state.value}"
        )

    try:
        response = await release_inventory(
            order.order_id
        )

    except httpx.RequestError as error:
        saga_compensations_executed_total.labels(
            outcome="failed"
        ).inc()

        logger.warning(
            "Inventory release unavailable for %s: %s",
            order.order_id,
            error,
        )

        raise InventoryCompensationPending(
            "Inventory compensation pending"
        ) from error

    if response.status_code != 200:
        saga_compensations_executed_total.labels(
            outcome="failed"
        ).inc()

        logger.warning(
            "Inventory release failed for %s: HTTP %s",
            order.order_id,
            response.status_code,
        )

        raise InventoryCompensationPending(
            f"Inventory release returned "
            f"HTTP {response.status_code}"
        )

    try:
        body = response.json()

    except ValueError as error:
        saga_compensations_executed_total.labels(
            outcome="failed"
        ).inc()

        raise InventoryCompensationPending(
            "Invalid Inventory release response"
        ) from error

    if (
        not isinstance(body, dict)
        or body.get("status") != "RELEASED"
        or body.get("order_id") != str(order.order_id)
    ):
        saga_compensations_executed_total.labels(
            outcome="failed"
        ).inc()

        raise InventoryCompensationPending(
            "Unexpected Inventory release response"
        )

    # O Inventory confirmou a libertacao.
    saga_compensations_executed_total.labels(
        outcome="success"
    ).inc()

    # Persistir o resultado na OrderDB.
    abort_compensated_saga(
        order.order_id
    )

    order.status = OrderStatus.FAILED

    logger.info(
        "Saga compensated successfully for %s",
        order.order_id,
    )


def _mark_payment_unknown(
    order: OrderResponse,
    reason: str,
) -> None:
    """
    Marca um pagamento como incerto.

    Nao confirma a compra.
    Nao liberta os bilhetes.
    """

    saga = get_saga(order.order_id)

    if saga is None:
        raise ValueError("Saga not found")

    state = SagaState(saga["state"])

    if state == SagaState.PAYMENT_PENDING:
        transition_saga(
            order.order_id,
            SagaState.PAYMENT_PENDING,
            SagaState.PAYMENT_UNKNOWN,
            reason,
        )


async def resolve_payment(order: OrderResponse) -> str | None:
    """Only a persistent cancellation allows us to release a possibly paid order."""
    try:
        response = await cancel_payment(order.order_id)
    except httpx.RequestError as error:
        logger.warning("Payment cancellation unavailable for %s: %s", order.order_id, error)
        return None

    if response.status_code != 200:
        logger.warning(
            "Payment cancellation HTTP %s for %s", response.status_code, order.order_id,
        )
        return None

    try:
        body = response.json()
    except ValueError:
        return None

    if not isinstance(body, dict) or body.get("order_id") != str(order.order_id):
        return None

    status = body.get("status")
    if status == "SUCCESS":
        payment = body.get("payment")
        if (
            not isinstance(payment, dict)
            or payment.get("status") != "SUCCESS"
            or payment.get("order_id") != str(order.order_id)
            or payment.get("amount") != f"{order.total_amount:.2f}"
        ):
            return None
        return status

    if status == "CANCELLED" and body.get("payment") is None:
        return status

    return None


async def _resolve_rejection(order: OrderResponse, reason: str) -> None:
    decision = await resolve_payment(order)
    if decision == "SUCCESS":
        complete_saga_with_outbox(order, expected_state=SagaState.PAYMENT_PENDING)
        return
    if decision != "CANCELLED":
        _mark_payment_unknown(order, "Payment cancellation unconfirmed")
        raise PaymentResultUnknown("Payment cancellation unconfirmed")
    await _compensate_after_payment(order, reason)
    raise PaymentRejected(reason)


async def _compensate_after_payment(
    order: OrderResponse,
    reason: str,
) -> None:
    """
    Pagamento definitivamente nao cobrado:
    PAYMENT_PENDING -> COMPENSATION_PENDING e liberta a reserva.

    Propaga InventoryCompensationPending se o release
    nao for confirmado; o worker de recuperacao repete-o.
    """

    transition_saga(
        order.order_id,
        SagaState.PAYMENT_PENDING,
        SagaState.COMPENSATION_PENDING,
        reason,
    )

    try:
        await compensate_saga(order)

    except InventoryCompensationPending:
        logger.warning(
            "Compensation pending for order %s",
            order.order_id,
        )
        raise


async def process_payment_for_saga(
    order: OrderResponse,
) -> None:
    """
    Processa o pagamento de uma Saga.

    Sucesso:
        Order -> CONFIRMED
        Saga -> COMPLETED
        Outbox -> OrderCreated

    Recusa definitiva:
        Compensar a reserva.

    Resultado incerto:
        Saga -> PAYMENT_UNKNOWN
        Manter a Order PENDING.
    """

    saga = get_saga(order.order_id)

    if saga is None:
        raise ValueError("Saga not found")

    state = SagaState(saga["state"])

    if state != SagaState.RESERVED:
        raise ValueError(
            f"Cannot start payment in state "
            f"{state.value}"
        )

    transition_saga(
        order.order_id,
        SagaState.RESERVED,
        SagaState.PAYMENT_PENDING,
    )

    try:
        response = await process_payment(
            order.order_id,
            order.total_amount,
        )

    except CircuitOpenError as error:
        # O retry so propaga CircuitOpenError quando nenhuma chamada
        # foi feita nesta invocacao: nao houve cobranca.
        try:
            await _compensate_after_payment(
                order,
                "Circuit open: Payment not called",
            )

        except InventoryCompensationPending:
            pass

        raise PaymentUnavailable(
            "Payment system unavailable"
        ) from error

    except PaymentFailedError:
        return await _resolve_rejection(order, "Payment recorded FAILED")

    except (
        TemporaryPaymentError,
        httpx.RequestError,
        TimeoutError,
    ) as error:
        _mark_payment_unknown(
            order,
            str(error),
        )

        logger.warning(
            "Payment result unknown for order %s: %s",
            order.order_id,
            error,
        )

        raise PaymentResultUnknown(
            "Payment result unknown"
        ) from error

    if response.status_code in (200, 201):
        try:
            body = response.json()
        except ValueError:
            body = None

        if (
            isinstance(body, dict)
            and body.get("status") == "SUCCESS"
        ):
            complete_saga_with_outbox(
                order,
                expected_state=SagaState.PAYMENT_PENDING,
            )

            logger.info(
                "Saga completed for order %s",
                order.order_id,
            )
            return

        _mark_payment_unknown(
            order,
            "Unexpected Payment success response",
        )

        raise PaymentResultUnknown(
            "Unexpected Payment success response"
        )

    if response.status_code == 422:
        return await _resolve_rejection(order, "Payment rejected request")

    _mark_payment_unknown(
        order,
        f"Payment HTTP {response.status_code}",
    )

    raise PaymentResultUnknown(
        f"Payment returned HTTP {response.status_code}"
    )
