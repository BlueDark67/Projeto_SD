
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

RABBITMQ_EXCHANGE = os.getenv(
    "RABBITMQ_EXCHANGE",
    "orders.exchange"
)

RABBITMQ_ROUTING_KEY = os.getenv(
    "RABBITMQ_ROUTING_KEY",
    "order.created"
)


async def publish_order_created(order):
    connection = await aio_pika.connect_robust(
        RABBITMQ_URL
    )

    try:
        channel = await connection.channel(
            publisher_confirms=True,
            on_return_raises=True,
        )

        exchange = await channel.declare_exchange(
            RABBITMQ_EXCHANGE,
            aio_pika.ExchangeType.DIRECT,
            durable=True,
        )

        queue = await channel.declare_queue(
            RABBITMQ_QUEUE,
            durable=True,
        )

        await queue.bind(
            exchange,
            routing_key=RABBITMQ_ROUTING_KEY,
        )

        event = {
            "type": "OrderCreated",
            "order_id": str(order.order_id),
            "email": str(order.email),
        }

        message = aio_pika.Message(
            body=json.dumps(event).encode("utf-8"),
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        )

        await exchange.publish(
            message,
            routing_key=RABBITMQ_ROUTING_KEY,
            mandatory=True,
        )

    finally:
        await connection.close()
