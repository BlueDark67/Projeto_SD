import os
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