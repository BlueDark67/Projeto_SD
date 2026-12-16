import asyncio
import logging
import os

import httpx

from uuid import UUID

from services.saga_orchestrator import (
    InventoryCompensationPending,
    compensate_saga,
)
from services.saga_leases import saga_lease, SagaLeaseUnavailable
from clients.payment_client import get_payment_status
from services.saga_storage import (
    complete_saga_with_outbox,
    get_pending_compensations,
    transition_saga,
)
from storage import get_order


logger = logging.getLogger(__name__)


RECOVERY_INTERVAL_SECONDS = float(
    os.getenv(
        "SAGA_RECOVERY_INTERVAL_SECONDS",
        "10",
    )
)


async def recover_pending_compensations() -> dict:
    """
    Recupera compensacoes pendentes depois
    de uma falha ou reinicio do Order.

    Apenas processa Sagas no estado:
      COMPENSATION_PENDING

    Nao executa pagamentos e nao confirma encomendas.
    """

    pending = get_pending_compensations()

    recovered = 0
    failed = 0

    for saga in pending:
        order_id = UUID(saga["order_id"])

        order = get_order(order_id)

        if order is None:
            logger.error(
                "Order not found during Saga recovery: %s",
                order_id,
            )

            failed += 1
            continue

        try:
            async with saga_lease(order_id):
                # Voltar a confirmar o estado depois de obter o lease.
                from services.saga_storage import get_saga, SagaState
                current = get_saga(order_id)
                if current is None or current["state"] != SagaState.COMPENSATION_PENDING.value:
                    continue
                await compensate_saga(order)

            recovered += 1

            logger.info(
                "Saga compensation recovered for %s",
                order_id,
            )

        except SagaLeaseUnavailable:
            logger.debug("Saga %s is being processed elsewhere", order_id)
            continue

        except InventoryCompensationPending:
            failed += 1

            logger.warning(
                "Saga compensation still pending for %s",
                order_id,
            )

        except Exception:
            failed += 1

            logger.exception(
                "Unexpected Saga recovery error for %s",
                order_id,
            )

    return {
        "pending_found": len(pending),
        "recovered": recovered,
        "failed": failed,
    }


async def saga_compensation_recovery_worker() -> None:
    """
    Executa periodicamente a recuperacao
    das compensacoes pendentes.

    O intervalo e configuravel atraves de:
      SAGA_RECOVERY_INTERVAL_SECONDS

    Valor por defeito:
      10 segundos

    Tambem retoma reservas interrompidas e reconcilia
    pagamentos desconhecidos (consulta GET, sem repetir cobrancas).
    """

    if RECOVERY_INTERVAL_SECONDS <= 0:
        raise ValueError(
            "SAGA_RECOVERY_INTERVAL_SECONDS "
            "must be positive"
        )

    logger.info(
        "Saga compensation recovery worker started"
    )

    try:
        while True:
            try:
                result = await recover_pending_compensations()

                if result["pending_found"] > 0:
                    logger.info(
                        "Saga recovery: pending=%s "
                        "recovered=%s failed=%s",
                        result["pending_found"],
                        result["recovered"],
                        result["failed"],
                    )

            except Exception:
                logger.exception(
                    "Unexpected error in Saga recovery worker"
                )

            try:
                reservation_result = await recover_interrupted_reservations()
                if reservation_result["pending_found"]:
                    logger.info("Reservation recovery: %s", reservation_result)
            except Exception:
                logger.exception("Unexpected reservation recovery worker error")

            try:
                payment_result = await recover_unknown_payments()
                if payment_result["pending_found"]:
                    logger.info("Payment recovery: %s", payment_result)
            except Exception:
                logger.exception("Unexpected payment recovery worker error")

            await asyncio.sleep(
                RECOVERY_INTERVAL_SECONDS
            )

    except asyncio.CancelledError:
        logger.info(
            "Saga compensation recovery worker stopped"
        )
        raise

# ---------------------------------------------
# ETAPA 37 - RECUPERACAO DE RESERVAS
# ---------------------------------------------

from datetime import datetime, timezone

from services.saga_orchestrator import (
    InventoryStockError,
    InventoryConflictError,
    InventoryReservationUnknown,
    PaymentResultUnknown,
    PaymentRejected,
    reserve_for_saga,
    process_payment_for_saga,
)
from services.saga_storage import SagaState, get_recoverable_sagas, get_saga

RESERVATION_RECOVERY_GRACE_SECONDS = float(
    os.getenv("SAGA_RESERVATION_RECOVERY_GRACE_SECONDS", "60")
)

_RECOVERABLE_RESERVATION_STATES = frozenset({
    SagaState.RESERVE_PENDING.value,
    SagaState.RESERVATION_UNKNOWN.value,
    SagaState.RESERVED.value,
})


RESERVATION_GIVE_UP_SECONDS = float(
    os.getenv("SAGA_RESERVATION_GIVE_UP_SECONDS", "300")
)


def _is_older_than(updated_at: str, now: datetime, seconds: float) -> bool:
    last_update = datetime.fromisoformat(updated_at)
    if last_update.tzinfo is None:
        # As datas da Saga sao sempre UTC; tolerar ficheiros antigos.
        last_update = last_update.replace(tzinfo=timezone.utc)
    return (now - last_update).total_seconds() >= seconds


def _reservation_is_stale(updated_at: str, now: datetime) -> bool:
    """Nao retoma operacoes acabadas de criar, mesmo antes de obterem lease."""
    return _is_older_than(updated_at, now, RESERVATION_RECOVERY_GRACE_SECONDS)


async def recover_interrupted_reservations() -> dict:
    """Retoma exclusivamente Sagas sem uma tentativa de pagamento registada.

    RESERVED e seguro para iniciar pagamento porque o processo normal grava
    PAYMENT_PENDING *antes* de chamar o Payment. Nunca retoma PAYMENT_PENDING
    ou PAYMENT_UNKNOWN: o pagamento pode ter sido executado.

    A reserva usa sempre o order_id original, idempotente no Inventory.
    O lease e verificado pelas transicoes SQLite apos chamadas externas.
    """
    if RESERVATION_RECOVERY_GRACE_SECONDS < 0:
        raise ValueError("Reservation recovery grace must not be negative")

    now = datetime.now(timezone.utc)
    candidates = [
        saga for saga in get_recoverable_sagas()
        if saga["state"] in _RECOVERABLE_RESERVATION_STATES
        and _reservation_is_stale(saga["updated_at"], now)
    ]
    recovered = 0
    failed = 0
    skipped = 0

    for candidate in candidates:
        order_id = UUID(candidate["order_id"])
        try:
            async with saga_lease(order_id):
                # Voltar a verificar: outro processo pode ter terminado entretanto.
                current = get_saga(order_id)
                if (
                    current is None
                    or current["state"] not in _RECOVERABLE_RESERVATION_STATES
                    or not _reservation_is_stale(current["updated_at"], datetime.now(timezone.utc))
                ):
                    skipped += 1
                    continue

                order = get_order(order_id)
                if order is None or order.status.value != "PENDING":
                    logger.error("Inconsistent order during recovery: %s", order_id)
                    failed += 1
                    continue

                if (
                    current["state"] == SagaState.RESERVATION_UNKNOWN.value
                    and _is_older_than(
                        current["updated_at"],
                        datetime.now(timezone.utc),
                        RESERVATION_GIVE_UP_SECONDS,
                    )
                ):
                    # Desistir: o release de um order_id desconhecido nao altera
                    # o stock e impede um reserve atrasado (ORDER_RELEASED).
                    transition_saga(
                        order_id,
                        SagaState.RESERVATION_UNKNOWN,
                        SagaState.COMPENSATION_PENDING,
                        "Reservation unknown for too long",
                    )
                    await compensate_saga(order)
                    recovered += 1
                    continue

                if current["state"] != SagaState.RESERVED.value:
                    await reserve_for_saga(order)

                # process_payment_for_saga persiste PAYMENT_PENDING ANTES de
                # qualquer chamada remota. Nao repetimos pagamentos desconhecidos.
                await process_payment_for_saga(order)
                recovered += 1
                logger.info("Interrupted reservation recovered: %s", order_id)

        except SagaLeaseUnavailable:
            skipped += 1
        except (InventoryStockError, PaymentRejected):
            # Falha definitiva ja ficou persistida na Saga/Order.
            recovered += 1
        except (
            InventoryReservationUnknown,
            InventoryConflictError,
            PaymentResultUnknown,
            InventoryCompensationPending,
        ) as error:
            # Estado permanece pendente/reconciliavel.
            logger.warning("Saga recovery pending for %s: %s", order_id, error)
            failed += 1
        except Exception:
            logger.exception("Unexpected reservation recovery error for %s", order_id)
            failed += 1

    return {
        "pending_found": len(candidates),
        "recovered": recovered,
        "failed": failed,
        "skipped": skipped,
    }


# ---------------------------------------------
# RECONCILIACAO DE PAGAMENTOS DESCONHECIDOS
# ---------------------------------------------

_UNRESOLVED_PAYMENT_STATES = frozenset({
    SagaState.PAYMENT_PENDING.value,
    SagaState.PAYMENT_UNKNOWN.value,
})


async def _lookup_payment_status(order) -> str | None:
    """
    Devolve SUCCESS, FAILED, PROCESSING ou NOT_FOUND, ou None se a
    resposta nao for fiavel (rede, HTTP != 200, corpo inesperado,
    SUCCESS que nao corresponde a esta compra).
    """
    try:
        response = await get_payment_status(order.order_id)
    except httpx.RequestError as error:
        logger.warning("Payment lookup unavailable for %s: %s", order.order_id, error)
        return None

    if response.status_code != 200:
        logger.warning(
            "Payment lookup HTTP %s for %s", response.status_code, order.order_id,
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

    if status in ("FAILED", "PROCESSING", "NOT_FOUND"):
        return status

    return None


async def recover_unknown_payments() -> dict:
    """
    Resolve Sagas em PAYMENT_UNKNOWN (ou PAYMENT_PENDING apos um reinicio)
    consultando o Payment com GET, sem nunca repetir o POST /payments.

      SUCCESS            -> COMPLETED + OrderCreated no outbox
      FAILED / NOT_FOUND -> compensar (release) -> ABORTED, Order FAILED
      PROCESSING / erro  -> mantem o estado e volta a tentar

    So age depois da carencia SAGA_RESERVATION_RECOVERY_GRACE_SECONDS,
    maior que o tempo maximo de uma chamada ao Payment com retries.
    """
    now = datetime.now(timezone.utc)
    candidates = [
        saga for saga in get_recoverable_sagas()
        if saga["state"] in _UNRESOLVED_PAYMENT_STATES
        and _reservation_is_stale(saga["updated_at"], now)
    ]
    resolved = 0
    failed = 0
    skipped = 0

    for candidate in candidates:
        order_id = UUID(candidate["order_id"])
        try:
            async with saga_lease(order_id):
                current = get_saga(order_id)
                if (
                    current is None
                    or current["state"] not in _UNRESOLVED_PAYMENT_STATES
                    or not _reservation_is_stale(current["updated_at"], datetime.now(timezone.utc))
                ):
                    skipped += 1
                    continue

                order = get_order(order_id)
                if order is None or order.status.value != "PENDING":
                    logger.error("Inconsistent order during payment recovery: %s", order_id)
                    failed += 1
                    continue

                state = SagaState(current["state"])
                status = await _lookup_payment_status(order)

                if status == "SUCCESS":
                    complete_saga_with_outbox(order, expected_state=state)
                    resolved += 1
                    logger.info("Payment confirmed by lookup for %s", order_id)
                elif status in ("FAILED", "NOT_FOUND"):
                    # O lookup devolve PROCESSING enquanto um POST segura o lock da
                    # order e so atuamos apos a carencia (> tempo maximo da chamada)
                    # sob lease: nenhuma cobranca pode ainda chegar. Seguro libertar.
                    transition_saga(
                        order_id,
                        state,
                        SagaState.COMPENSATION_PENDING,
                        f"Payment lookup: {status}",
                    )
                    await compensate_saga(order)
                    resolved += 1
                    logger.info("Payment %s by lookup, released %s", status, order_id)
                elif status == "PROCESSING":
                    skipped += 1
                else:
                    failed += 1

        except SagaLeaseUnavailable:
            skipped += 1
        except InventoryCompensationPending:
            # A Saga ficou em COMPENSATION_PENDING: o worker repete o release.
            failed += 1
        except Exception:
            logger.exception("Unexpected payment recovery error for %s", order_id)
            failed += 1

    return {
        "pending_found": len(candidates),
        "recovered": resolved,
        "failed": failed,
        "skipped": skipped,
    }
