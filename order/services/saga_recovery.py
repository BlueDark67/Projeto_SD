import asyncio
import logging
import os

from uuid import UUID

from services.saga_orchestrator import (
    InventoryCompensationPending,
    compensate_saga,
)
from services.saga_leases import saga_lease, SagaLeaseUnavailable
from services.saga_storage import (
    get_pending_compensations,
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

    Nao tenta reconciliar pagamentos desconhecidos.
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

            await asyncio.sleep(
                RECOVERY_INTERVAL_SECONDS
            )

    except asyncio.CancelledError:
        logger.info(
            "Saga compensation recovery worker stopped"
        )
        raise
