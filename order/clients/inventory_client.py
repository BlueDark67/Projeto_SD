
import os
from uuid import UUID

import httpx


INVENTORY_URL = os.getenv(
    "INVENTORY_URL",
    "http://inventory:8005",
).rstrip("/")

INVENTORY_TIMEOUT = float(
    os.getenv("INVENTORY_TIMEOUT", "5.0")
)


async def reserve_inventory(
    order_id: UUID,
    event_id: int,
    quantity: int,
) -> httpx.Response:
    """
    Reserve tickets for an order.

    Inventory ensures idempotency using order_id.
    The same order_id and data must not reserve twice.
    """

    payload = {
        "order_id": str(order_id),
        "event_id": event_id,
        "quantity": quantity,
    }

    async with httpx.AsyncClient(
        timeout=INVENTORY_TIMEOUT
    ) as client:
        return await client.post(
            f"{INVENTORY_URL}/inventory/reserve",
            json=payload,
        )


async def release_inventory(
    order_id: UUID,
) -> httpx.Response:
    """
    Release a reservation after a failed payment.

    Repeated releases for the same order_id
    must not restore tickets more than once.
    """

    payload = {
        "order_id": str(order_id),
    }

    async with httpx.AsyncClient(
        timeout=INVENTORY_TIMEOUT
    ) as client:
        return await client.post(
            f"{INVENTORY_URL}/inventory/release",
            json=payload,
        )
