import os
import httpx

CATALOG_URL = os.getenv(
    "CATALOG_URL",
    "http://localhost:8001"
)

async def get_events_from_catalog():
    async with httpx.AsyncClient(timeout=5.0) as client:
        response = await client.get(f"{CATALOG_URL}/events")
        response.raise_for_status()
        return response.json()


async def get_event_from_catalog(event_id: int):
    async with httpx.AsyncClient(timeout=5.0) as client:
        response = await client.get(f"{CATALOG_URL}/events/{event_id}")
        response.raise_for_status()
        return response.json()
