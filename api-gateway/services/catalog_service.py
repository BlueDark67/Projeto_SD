import asyncio
import os
from time import monotonic

import httpx

CATALOG_URL = os.getenv(
    "CATALOG_URL",
    "http://localhost:8001"
)


class CatalogService:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client
        self._refresh = asyncio.Lock()
        self._events = b""
        self._expires = 0.0

    async def events(self) -> bytes:
        # A lista é estática. Uma única consulta por segundo e por réplica
        # evita que dezenas de clientes peçam a mesma atualização em simultâneo.
        async with self._refresh:
            if monotonic() >= self._expires:
                response = await self.client.get(f"{CATALOG_URL}/events")
                response.raise_for_status()
                if not isinstance(response.json(), list):
                    raise ValueError("Invalid catalog response")
                self._events = response.content
                self._expires = monotonic() + 1
            return self._events

    async def event(self, event_id: int):
        response = await self.client.get(f"{CATALOG_URL}/events/{event_id}")
        response.raise_for_status()
        return response.json()
