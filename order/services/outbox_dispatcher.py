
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


async def dispatch_pending_outbox_events() -> dict:
    """
    Publica eventos pendentes no RabbitMQ.

    Um evento só é marcado como publicado
    depois de o RabbitMQ confirmar a publicação.
    """

    published = 0
    failed = 0

    async with _dispatch_lock:

        events = get_pending_outbox_events()

        for event in events:

            try:

                order = get_order(
                    UUID(event["order_id"])
                )

                if order is None:
                    logger.error(
                        "Outbox event %s has no order",
                        event["id"],
                    )

                    failed += 1
                    continue

                await publish_order_created(order)

                mark_outbox_event_published(
                    event["id"]
                )

                published += 1

                logger.info(
                    "Outbox event %s published",
                    event["id"],
                )

            except Exception:

                failed += 1

                logger.exception(
                    "Failed to publish outbox event %s",
                    event["id"],
                )

    return {
        "published": published,
        "failed": failed,
    }
