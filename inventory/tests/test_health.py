import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from anyio import to_thread

from main import create_app


class HealthTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.app = create_app(Path(directory) / "inventory.db")
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://inventory",
        ))

    async def test_only_readiness_depends_on_local_startup(self):
        self.assertEqual((await self.client.get("/livez")).status_code, 200)
        self.assertEqual((await self.client.get("/readyz")).status_code, 503)
        async with self.app.router.lifespan_context(self.app):
            self.assertEqual((await self.client.get("/readyz")).status_code, 200)
        self.assertEqual((await self.client.get("/readyz")).status_code, 503)

    async def test_probes_do_not_wait_for_busy_workers_or_read_stock(self):
        async with self.app.router.lifespan_context(self.app):
            limiter = to_thread.current_default_thread_limiter()
            self.addCleanup(setattr, limiter, "total_tokens", limiter.total_tokens)
            limiter.total_tokens = 1
            with patch.object(self.app.state.metrics.repository, "list_stock") as list_stock:
                async with limiter:
                    for path in ("/livez", "/readyz"):
                        response = await asyncio.wait_for(self.client.get(path), timeout=1)
                        self.assertEqual(response.status_code, 200)
                list_stock.assert_not_called()
            metrics = await self.client.get("/metrics")
            self.assertNotIn("inventory_requests_total{", metrics.text)
