import os
from unittest.mock import patch
from uuid import uuid4

from support import InventoryTestCase


@patch.dict(os.environ, {"CATALOG_URL": "http://catalog:8001", "INVENTORY_MIN_TICKETS": "0"})
class StartupStockTests(InventoryTestCase):
    @patch("main.http_json")
    async def test_restart_preserves_reservation_and_adds_new_events(self, request):
        request.return_value = 200, [{"id": 1, "total_tickets": 10}]
        await self.start_app()
        order_id = str(uuid4())
        response = await self.client.post("/inventory/reserve", json={
            "event_id": 1, "quantity": 1, "order_id": order_id,
        })
        self.assertEqual(response.status_code, 200)

        request.return_value = 200, [
            {"id": 1, "total_tickets": 50}, {"id": 2, "total_tickets": 7},
        ]
        await self.start_app()
        self.assertEqual(await self.available(1), 9)
        self.assertEqual(await self.available(2), 7)
        await self.client.post("/inventory/release", json={"order_id": order_id})
        self.assertEqual(await self.available(1), 10)

    @patch("main.http_json", side_effect=OSError("Catalog offline"))
    async def test_catalog_unavailable_requires_persisted_stock(self, request):
        with self.assertRaises(OSError):
            await self.start_app()
        await self.set_stock(1, 0)
        await self.start_app()
        self.assertEqual(await self.available(), 0)

    @patch("main.http_json", return_value=(200, [{"id": 1, "total_tickets": 5}]))
    async def test_load_test_minimum(self, request):
        with patch.dict(os.environ, {"INVENTORY_MIN_TICKETS": "20000"}):
            await self.start_app()
        self.assertEqual(await self.available(), 20000)
