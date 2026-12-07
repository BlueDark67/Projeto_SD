import sqlite3
import unittest
from unittest.mock import patch

from support import InventoryTestCase


class StockTests(InventoryTestCase):
    async def assert_storage_failure_is_503(self, method, call):
        repository = self.app.state.inventory_service.repository
        error = sqlite3.OperationalError("database is locked")
        with patch.object(repository, method, side_effect=error), self.assertLogs(level="ERROR"):
            response = await call()
        self.assertEqual(
            (response.status_code, response.json()["detail"]["code"]),
            (503, "INVENTORY_UNAVAILABLE"),
        )

    async def test_busy_database_on_set_stock_is_503(self):
        await self.assert_storage_failure_is_503("set_stock", lambda: self.set_stock(1, 20))

    async def test_busy_database_on_read_is_503(self):
        await self.assert_storage_failure_is_503(
            "get_stock", lambda: self.client.get("/inventory/1"),
        )

    async def test_set_stock_then_read_it(self):
        expected = {"event_id": 1, "total_tickets": 20, "available_tickets": 20}
        created = await self.set_stock(1, 20)
        self.assertEqual((created.status_code, created.json()), (200, expected))
        read = await self.client.get("/inventory/1")
        self.assertEqual((read.status_code, read.json()), (200, expected))

    async def test_unknown_event_is_404(self):
        response = await self.client.get("/inventory/99")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["detail"]["code"], "EVENT_NOT_FOUND")

    async def test_setting_stock_again_overwrites_it(self):
        await self.set_stock(1, 20)
        await self.set_stock(1, 5)
        read = await self.client.get("/inventory/1")
        self.assertEqual(read.json(), {"event_id": 1, "total_tickets": 5, "available_tickets": 5})

    async def test_zero_tickets_is_allowed(self):
        response = await self.set_stock(1, 0)
        self.assertEqual(response.status_code, 200)

    async def test_invalid_values_are_422(self):
        for event_id, total in ((1, -1), (0, 5), (1, 2147483648), (2147483648, 5)):
            with self.subTest(event_id=event_id, total=total):
                response = await self.set_stock(event_id, total)
                self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
