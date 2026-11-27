import os

from decimal import Decimal
from uuid import UUID

import httpx


PAYMENT_URL = os.getenv(
    "PAYMENT_URL",
    "http://payment:8004"
)

PAYMENT_TIMEOUT = float(
    os.getenv("PAYMENT_TIMEOUT", "5.0")
)


async def create_payment(
    order_id: UUID,
    amount: Decimal
) -> httpx.Response:

    payload = {
        "order_id": str(order_id),
        "amount": f"{amount:.2f}"
    }

    async with httpx.AsyncClient(
        timeout=PAYMENT_TIMEOUT
    ) as client:
        response = await client.post(
            f"{PAYMENT_URL}/payments",
            json=payload
        )

    return response