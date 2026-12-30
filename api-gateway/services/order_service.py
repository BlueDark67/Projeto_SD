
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
    client: httpx.AsyncClient,
    order_data: dict,
) -> httpx.Response:
    return await client.post(f"{ORDER_URL}/orders", json=order_data, timeout=ORDER_TIMEOUT)


async def get_order_from_service(
    client: httpx.AsyncClient,
    order_id: UUID,
) -> httpx.Response:
    return await client.get(f"{ORDER_URL}/orders/{order_id}", timeout=ORDER_TIMEOUT)
