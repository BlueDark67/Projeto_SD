import tempfile
import unittest
from pathlib import Path

import httpx

from main import create_app


class InventoryTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "inventory.db"
        self.app, self.client = await self.start_app()

    async def start_app(self):
        app = create_app(database_path=self.path)
        lifespan = app.router.lifespan_context(app)
        await lifespan.__aenter__()
        self.addAsyncCleanup(lifespan.__aexit__, None, None, None)
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://inventory",
        )
        self.addAsyncCleanup(client.aclose)
        return app, client

    async def set_stock(self, event_id, total_tickets):
        return await self.client.post("/inventory/stock", json={
            "event_id": event_id, "total_tickets": total_tickets,
        })

    async def available(self, event_id=1):
        response = await self.client.get(f"/inventory/{event_id}")
        return response.json()["available_tickets"]
