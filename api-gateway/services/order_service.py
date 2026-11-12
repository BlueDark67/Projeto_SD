import os
from uuid import UUID

import httpx


ORDER_URL = os.getenv(
    "ORDER_URL",
    "http://localhost:8002"
)


async def create_order_in_service(order_data: dict):
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.post(
            f"{ORDER_URL}/orders",
            json=order_data
        )

        return response


async def get_order_from_service(order_id: UUID):
    async with httpx.AsyncClient(timeout=10.0) as client:
        return await client.get(f"{ORDER_URL}/orders/{order_id}")
