import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from consumers.order_created_consumer import process_order_created, start_consumer


PAYLOAD = {
    "type": "OrderCreated",
    "order_id": "2eea88a3-0546-4507-bfd8-937410f94975",
    "email": "integration@example.com",
}


def incoming(body=None):
    return SimpleNamespace(
        body=json.dumps(PAYLOAD).encode() if body is None else body,
        ack=AsyncMock(), reject=AsyncMock(),
    )


class ConsumerTests(unittest.IsolatedAsyncioTestCase):
    async def test_valid_event_sends_and_then_acknowledges(self):
        message = incoming()
        with patch("consumers.order_created_consumer.send_notification", new_callable=AsyncMock) as send:
            await process_order_created(message)
        send.assert_awaited_once_with(order_id=PAYLOAD["order_id"], email=PAYLOAD["email"])
        message.ack.assert_awaited_once_with()
        message.reject.assert_not_awaited()

    async def test_in_progress_send_is_not_acknowledged_or_rejected(self):
        entered, release = asyncio.Event(), asyncio.Event()
        message = incoming()

        async def send(**kwargs):
            entered.set()
            await release.wait()

        with patch("consumers.order_created_consumer.send_notification", side_effect=send):
            task = asyncio.create_task(process_order_created(message))
            try:
                await asyncio.wait_for(entered.wait(), 3)
                message.ack.assert_not_awaited()
                message.reject.assert_not_awaited()
                release.set()
                await asyncio.wait_for(task, 3)
            finally:
                release.set()
                await asyncio.gather(task, return_exceptions=True)
        message.ack.assert_awaited_once_with()
        message.reject.assert_not_awaited()

    async def test_invalid_event_is_rejected_without_sending(self):
        bodies = (b"{", b'{"type":"PaymentFailed"}',
                  b'{"type":"OrderCreated","order_id":"","email":"x"}')
        for body in bodies:
            with self.subTest(body=body):
                message = incoming(body)
                with patch("consumers.order_created_consumer.send_notification", new_callable=AsyncMock) as send:
                    with self.assertLogs("consumers.order_created_consumer", level="ERROR"):
                        await process_order_created(message)
                send.assert_not_awaited()
                message.reject.assert_awaited_once_with(requeue=False)
                message.ack.assert_not_awaited()

    async def test_failed_send_is_rejected_without_ack(self):
        message = incoming()
        with patch("consumers.order_created_consumer.send_notification", new_callable=AsyncMock,
                   side_effect=RuntimeError("Simulated sending failure")) as send:
            await process_order_created(message)
        send.assert_awaited_once_with(order_id=PAYLOAD["order_id"], email=PAYLOAD["email"])
        message.reject.assert_awaited_once_with(requeue=False)
        message.ack.assert_not_awaited()


class ConsumerStartupTests(unittest.IsolatedAsyncioTestCase):
    def broker(self):
        queue = SimpleNamespace(consume=AsyncMock())
        channel = SimpleNamespace(set_qos=AsyncMock(), declare_queue=AsyncMock(return_value=queue))
        connection = SimpleNamespace(channel=AsyncMock(return_value=channel), close=AsyncMock())
        return connection, channel, queue

    async def test_subscribes_to_durable_configured_queue_with_prefetch_one(self):
        connection, channel, queue = self.broker()
        with patch("consumers.order_created_consumer.RABBITMQ_URL", "amqp://rabbitmq:5672/"):
            with patch("consumers.order_created_consumer.RABBITMQ_QUEUE", "integration_order_created"):
                with patch("consumers.order_created_consumer.aio_pika.connect_robust", new_callable=AsyncMock,
                           return_value=connection) as connect:
                    result = await start_consumer()
        connect.assert_awaited_once_with("amqp://rabbitmq:5672/")
        channel.set_qos.assert_awaited_once_with(prefetch_count=1)
        channel.declare_queue.assert_awaited_once_with("integration_order_created", durable=True)
        queue.consume.assert_awaited_once_with(process_order_created)
        self.assertIs(result, connection)
        connection.close.assert_not_awaited()

    async def test_missing_url_fails_before_connecting(self):
        with patch("consumers.order_created_consumer.RABBITMQ_URL", None):
            with patch("consumers.order_created_consumer.aio_pika.connect_robust", new_callable=AsyncMock) as connect:
                with self.assertRaisesRegex(RuntimeError, "RABBITMQ_URL is not configured"):
                    await start_consumer()
        connect.assert_not_awaited()

    async def test_failed_setup_closes_connection(self):
        for failure in ("channel", "qos", "queue", "consume"):
            with self.subTest(failure=failure):
                connection, channel, queue = self.broker()
                operation = {"channel": connection.channel, "qos": channel.set_qos,
                             "queue": channel.declare_queue, "consume": queue.consume}[failure]
                operation.side_effect = RuntimeError("Simulated setup failure")
                with patch("consumers.order_created_consumer.RABBITMQ_URL", "amqp://rabbitmq:5672/"):
                    with patch("consumers.order_created_consumer.aio_pika.connect_robust", new_callable=AsyncMock,
                               return_value=connection):
                        with self.assertRaisesRegex(RuntimeError, "Simulated setup failure"):
                            await start_consumer()
                connection.close.assert_awaited_once_with()


if __name__ == "__main__":
    unittest.main()
