
import asyncio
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


# Ligacao, canal e exchange partilhados: abrir uma ligacao por evento custava ~30 ms
# e, com o lock do outbox, limitava o debito do Order.
_connection = None
_channel = None
_exchange = None
_connect_lock = asyncio.Lock()


async def _get_exchange():

    global _connection, _channel, _exchange

    if (
        _exchange is not None
        and not _connection.is_closed
        and not _channel.is_closed
    ):
        return _exchange

    async with _connect_lock:

        if (
            _exchange is not None
            and not _connection.is_closed
            and not _channel.is_closed
        ):
            return _exchange

        await close_publisher()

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

        except BaseException:
            await connection.close()
            raise

        _connection = connection
        _channel = channel
        _exchange = exchange

        return exchange


async def close_publisher() -> None:

    global _connection, _channel, _exchange

    connection = _connection
    _connection = _channel = _exchange = None

    if connection is not None:
        try:
            await connection.close()
        except Exception:
            pass


async def publish_order_created(order):

    exchange = await _get_exchange()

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

    try:
        await exchange.publish(
            message,
            routing_key=RABBITMQ_ROUTING_KEY,
            mandatory=True,
        )

    except BaseException:
        # Forca nova ligacao e redeclaracao na proxima tentativa.
        await close_publisher()
        raise
