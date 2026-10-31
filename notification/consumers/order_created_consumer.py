import logging
import aio_pika

from config import RABBITMQ_QUEUE, RABBITMQ_URL

from aio_pika.abc import AbstractIncomingMessage
from pydantic import ValidationError

from model.order_created import OrderCreated
from services.notification_service import send_notification


logger = logging.getLogger(__name__)


async def process_order_created(
    message: AbstractIncomingMessage,
) -> None:
    try:
        event = OrderCreated.model_validate_json(message.body)
    except ValidationError:
        logger.exception("Invalid OrderCreated message")
        await message.reject(requeue=False)
        return

    try:
        await send_notification(
            order_id=event.order_id,
            email=event.email,
        )
    except Exception:
        await message.reject(requeue=False)
        return

    await message.ack()

async def start_consumer() -> aio_pika.RobustConnection:
    if not RABBITMQ_URL:
        raise RuntimeError("RABBITMQ_URL is not configured")

    connection = await aio_pika.connect_robust(RABBITMQ_URL)

    try:
        channel = await connection.channel()

        await channel.set_qos(prefetch_count=1)

        queue = await channel.declare_queue(
            RABBITMQ_QUEUE,
            durable=True,
        )

        await queue.consume(process_order_created)

        logger.info(
            "Notification consumer started: queue=%s",
            RABBITMQ_QUEUE,
        )

        return connection
    except Exception:
        await connection.close()
        raise