import asyncio
import logging
from unittest.mock import AsyncMock, patch

from prometheus_client import generate_latest

from services.notification_service import send_notification

logging.basicConfig(level=logging.INFO)


async def main():
    result = await send_notification(
        order_id="123",
        email="cliente@example.com",
    )

    print("Resultado:", result)

    with patch(
        "services.notification_service.asyncio.sleep",
        new_callable=AsyncMock,
        side_effect=RuntimeError("Simulated sending failure"),
    ):
        try:
            await send_notification(
                order_id="456",
                email="cliente@example.com",
            )
        except RuntimeError:
            print("Falha simulada recebida pelo teste.")
        else:
            raise AssertionError("A função deveria ter propagado a exceção.")

    for line in generate_latest().decode().splitlines():
        if line.startswith((
            "notifications_processed_total",
            "notification_processing_duration_seconds_count",
            "notification_processing_duration_seconds_sum",
        )):
            print(line)


if __name__ == "__main__":
    asyncio.run(main())
