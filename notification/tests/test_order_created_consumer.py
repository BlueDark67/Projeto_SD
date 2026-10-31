import asyncio
from unittest.mock import AsyncMock, patch

from consumers.order_created_consumer import process_order_created


async def main():
    valid_body = (
        b'{"type":"OrderCreated","order_id":"123",'
        b'"email":"cliente@example.com"}'
    )

    # Mensagem válida: processa e confirma.
    message = AsyncMock()
    message.body = valid_body

    with patch(
        "consumers.order_created_consumer.send_notification",
        new_callable=AsyncMock,
    ) as send:
        await process_order_created(message)

        send.assert_awaited_once_with(
            order_id="123",
            email="cliente@example.com",
        )
        message.ack.assert_awaited_once_with()
        message.reject.assert_not_awaited()

    print("PASS: mensagem válida processada e confirmada.")

    # Mensagem inválida: rejeita sem chamar o serviço.
    message = AsyncMock()
    message.body = b'{"type":"OtherEvent"}'

    with patch(
        "consumers.order_created_consumer.send_notification",
        new_callable=AsyncMock,
    ) as send:
        await process_order_created(message)

        send.assert_not_awaited()
        message.reject.assert_awaited_once_with(requeue=False)
        message.ack.assert_not_awaited()

    print("PASS: mensagem inválida rejeitada.")

    # Falha no serviço: rejeita sem confirmar.
    message = AsyncMock()
    message.body = valid_body

    with patch(
        "consumers.order_created_consumer.send_notification",
        new_callable=AsyncMock,
        side_effect=RuntimeError("Simulated sending failure"),
    ) as send:
        await process_order_created(message)

        send.assert_awaited_once_with(
            order_id="123",
            email="cliente@example.com",
        )
        message.reject.assert_awaited_once_with(requeue=False)
        message.ack.assert_not_awaited()

    print("PASS: mensagem rejeitada após falha no processamento.")


if __name__ == "__main__":
    asyncio.run(main())