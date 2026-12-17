
import asyncio
import logging
import os

from services import outbox_dispatcher


logger = logging.getLogger(__name__)

OUTBOX_POLL_INTERVAL = float(
    os.getenv("OUTBOX_POLL_INTERVAL", "10")
)

OUTBOX_DISPATCH_TIMEOUT = float(
    os.getenv("OUTBOX_DISPATCH_TIMEOUT", "8")
)


async def outbox_recovery_worker(ready: asyncio.Event) -> None:
    """
    Procura periodicamente eventos por publicar.

    Em caso de falha, os eventos continuam
    persistidos no SQLite para nova tentativa.
    """

    if OUTBOX_POLL_INTERVAL <= 0:
        raise ValueError(
            "OUTBOX_POLL_INTERVAL must be positive"
        )

    if OUTBOX_DISPATCH_TIMEOUT <= 0:
        raise ValueError(
            "OUTBOX_DISPATCH_TIMEOUT must be positive"
        )

    logger.info(
        "Outbox recovery worker started"
    )

    try:
        while True:
            ready.clear()
            retry = True
            try:
                result = await asyncio.wait_for(
                    outbox_dispatcher.dispatch_pending_outbox_events(),
                    timeout=OUTBOX_DISPATCH_TIMEOUT,
                )

                if result["published"] > 0:
                    logger.info(
                        "Outbox recovered %s events",
                        result["published"],
                    )

                retry = result["failed"] > 0
                if retry:
                    logger.warning(
                        "Outbox dispatch failed for %s events",
                        result["failed"],
                    )
                elif result["published"] == outbox_dispatcher.OUTBOX_BATCH_SIZE:
                    continue  # Pode haver outro lote, mesmo sem novas compras.

            except asyncio.TimeoutError:
                logger.warning(
                    "Outbox dispatch timed out"
                )

            except Exception:
                logger.exception(
                    "Unexpected outbox recovery error"
                )

            # Durante uma falha, evitar repetir todo o lote a cada nova compra.
            if retry:
                await asyncio.sleep(OUTBOX_POLL_INTERVAL)
                continue

            # Acorda com uma nova compra ou periodicamente para recuperar pendentes.
            try:
                await asyncio.wait_for(ready.wait(), timeout=OUTBOX_POLL_INTERVAL)
            except asyncio.TimeoutError:
                pass

    except asyncio.CancelledError:
        logger.info(
            "Outbox recovery worker stopped"
        )
        raise
