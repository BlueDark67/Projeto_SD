import asyncio
import logging

from time import perf_counter

from monitoring.metrics import (
    notification_processing_duration_seconds,
    notifications_processed_total,
)

logger = logging.getLogger(__name__)


async def send_notification(order_id: str, email: str) -> dict[str, str]:
    start_time = perf_counter()

    try:
        await asyncio.sleep(0.1)

        logger.info(
            "Notification sent: order_id=%s status=SENT",
            order_id,
        )

        notifications_processed_total.labels(status="SENT").inc()

        return {
            "order_id": order_id,
            "email": email,
            "status": "SENT",
        }
    except Exception:
        notifications_processed_total.labels(status="FAILED").inc()

        logger.exception(
            "Notification failed: order_id=%s status=FAILED",
            order_id,
        )

        raise
    finally:
        duration = perf_counter() - start_time
        notification_processing_duration_seconds.observe(duration)