
import os

from uuid import UUID

import httpx


ORDER_URL = os.getenv(
    "ORDER_URL",
    "http://localhost:8002",
)

ORDER_TIMEOUT = float(
    os.getenv("ORDER_TIMEOUT", "20.0")
)


async def create_order_in_service(
    order_data: dict,
) -> httpx.Response:

    async with httpx.AsyncClient(
        timeout=ORDER_TIMEOUT,
    ) as client:

        response = await client.post(
            f"{ORDER_URL}/orders",
            json=order_data,
        )

        return response


async def get_order_from_service(
    order_id: UUID,
) -> httpx.Response:

    async with httpx.AsyncClient(
        timeout=ORDER_TIMEOUT,
    ) as client:

        response = await client.get(
            f"{ORDER_URL}/orders/{order_id}"
        )

        return response
