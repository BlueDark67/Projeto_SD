"""Mede a fila do grupo05 sem criar filas nem retirar mensagens."""

import asyncio
import os

import aio_pika
from prometheus_client import Gauge, start_http_server


async def main():
    name = os.environ["RABBITMQ_QUEUE"]
    ready = Gauge("ticketmei_queue_messages_ready", "Mensagens por entregar", ["queue"])
    consumers = Gauge("ticketmei_queue_consumers", "Consumidores ligados", ["queue"])
    start_http_server(9101)
    while True:
        try:
            async with await aio_pika.connect(os.environ["RABBITMQ_URL"], timeout=10) as connection:
                channel = await connection.channel()
                while True:
                    queue = await channel.declare_queue(name, passive=True, timeout=5)
                    state = queue.declaration_result
                    ready.labels(name).set(state.message_count)
                    consumers.labels(name).set(state.consumer_count)
                    await asyncio.sleep(10)
        except aio_pika.exceptions.CONNECTION_EXCEPTIONS as error:
            ready.clear()
            consumers.clear()
            print("Fila indisponível", type(error).__name__)
            await asyncio.sleep(10)


if __name__ == "__main__":
    asyncio.run(main())
