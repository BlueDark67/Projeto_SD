
import asyncio
import logging

from uuid import UUID

from messaging.publisher import publish_order_created

from storage import (
    get_order,
    get_pending_outbox_events,
    mark_outbox_event_published,
)


logger = logging.getLogger(__name__)

_dispatch_lock = asyncio.Lock()
OUTBOX_BATCH_SIZE = 32


async def dispatch_pending_outbox_events() -> dict:
    """
    Publica eventos pendentes no RabbitMQ.

    Um evento só é marcado como publicado
    depois de o RabbitMQ confirmar a publicação.
    """

    async with _dispatch_lock:

        # Limitar as publicacoes simultaneas quando se acumulam confirmacoes.
        events = get_pending_outbox_events(limit=OUTBOX_BATCH_SIZE)

        # Em paralelo: cada publicacao espera a confirmacao do RabbitMQ (~20 ms)
        # e, em serie, isso limitava o debito a ~40 eventos/s.
        results = await asyncio.gather(
            *(_dispatch_event(event) for event in events)
        )

    published = sum(results)

    return {
        "published": published,
        "failed": len(results) - published,
    }


async def _dispatch_event(event: dict) -> bool:

    try:

        order = get_order(
            UUID(event["order_id"])
        )

        if order is None:
            logger.error(
                "Outbox event %s has no order",
                event["id"],
            )

            return False

        await publish_order_created(order)

        mark_outbox_event_published(
            event["id"]
        )

        logger.info(
            "Outbox event %s published",
            event["id"],
        )

        return True

    except Exception:

        logger.exception(
            "Failed to publish outbox event %s",
            event["id"],
        )

        return False
