
import asyncio
import logging
import os

from services.outbox_dispatcher import (
    dispatch_pending_outbox_events,
)


logger = logging.getLogger(__name__)

OUTBOX_POLL_INTERVAL = float(
    os.getenv("OUTBOX_POLL_INTERVAL", "10")
)

OUTBOX_DISPATCH_TIMEOUT = float(
    os.getenv("OUTBOX_DISPATCH_TIMEOUT", "8")
)


async def outbox_recovery_worker() -> None:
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

            try:
                result = await asyncio.wait_for(
                    dispatch_pending_outbox_events(),
                    timeout=OUTBOX_DISPATCH_TIMEOUT,
                )

                if result["published"] > 0:
                    logger.info(
                        "Outbox recovered %s events",
                        result["published"],
                    )

                if result["failed"] > 0:
                    logger.warning(
                        "Outbox dispatch failed for %s events",
                        result["failed"],
                    )

            except asyncio.TimeoutError:
                logger.warning(
                    "Outbox dispatch timed out"
                )

            except Exception:
                logger.exception(
                    "Unexpected outbox recovery error"
                )

            await asyncio.sleep(
                OUTBOX_POLL_INTERVAL
            )

    except asyncio.CancelledError:
        logger.info(
            "Outbox recovery worker stopped"
        )
        raise
