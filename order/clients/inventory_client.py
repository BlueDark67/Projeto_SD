
import os
from uuid import UUID

import httpx
from httpx_aiohttp import HttpxAiohttpClient


INVENTORY_URL = os.getenv(
    "INVENTORY_URL",
    "http://inventory:8005",
).rstrip("/")

INVENTORY_TIMEOUT = float(
    os.getenv("INVENTORY_TIMEOUT", "5.0")
)

# Reutilizar o pool HTTP nas reservas e nas compensações.
_client: httpx.AsyncClient | None = None


def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = HttpxAiohttpClient(timeout=INVENTORY_TIMEOUT)
    return _client


async def close_inventory_client() -> None:
    global _client
    client, _client = _client, None
    if client is not None:
        await client.aclose()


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

    return await _get_client().post(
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

    return await _get_client().post(
        f"{INVENTORY_URL}/inventory/release",
        json=payload,
    )
