
import json
import os

import aio_pika


RABBITMQ_URL = os.getenv(
    "RABBITMQ_URL",
    "amqp://guest:guest@rabbitmq:5672/"
)

RABBITMQ_QUEUE = os.getenv(
    "RABBITMQ_QUEUE",
    "order_created"
)


async def publish_order_created(order):
    connection = await aio_pika.connect_robust(
        RABBITMQ_URL
    )

    try:
        channel = await connection.channel(
            publisher_confirms=True
        )

        queue = await channel.declare_queue(
            RABBITMQ_QUEUE,
            durable=True
        )

        event = {
            "type": "OrderCreated",
            "order_id": str(order.order_id),
            "email": str(order.email)
        }

        message = aio_pika.Message(
            body=json.dumps(event).encode("utf-8"),
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT
        )

        await channel.default_exchange.publish(
            message,
            routing_key=queue.name,
            mandatory=True
        )

    finally:
        await connection.close()
