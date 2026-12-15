import asyncio
import sqlite3
import unittest
from unittest.mock import patch
from uuid import uuid4

from support import InventoryTestCase


class ReleaseTests(InventoryTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.set_stock(1, 20)

    async def reserve(self, order_id, quantity=1):
        return await self.client.post("/inventory/reserve", json={
            "order_id": str(order_id), "event_id": 1, "quantity": quantity,
        })

    async def release(self, order_id, client=None):
        return await (client or self.client).post(
            "/inventory/release", json={"order_id": str(order_id)},
        )

    def assert_released(self, response, order_id):
        self.assertEqual(
            (response.status_code, response.json()),
            (200, {"order_id": str(order_id), "status": "RELEASED"}),
        )

    def assert_order_released(self, response):
        self.assertEqual(
            (response.status_code, response.json()["detail"]["code"]), (409, "ORDER_RELEASED"),
        )

    async def test_release_returns_tickets(self):
        order_id = uuid4()
        await self.reserve(order_id, quantity=3)
        self.assert_released(await self.release(order_id), order_id)
        self.assertEqual(await self.available(), 20)

    async def test_releasing_twice_returns_tickets_once(self):
        order_id = uuid4()
        await self.reserve(uuid4(), quantity=5)
        await self.reserve(order_id, quantity=3)
        await self.release(order_id)
        self.assert_released(await self.release(order_id), order_id)
        self.assertEqual(await self.available(), 15)

    async def test_released_order_cannot_reserve_again(self):
        order_id = uuid4()
        await self.reserve(order_id)
        await self.release(order_id)
        self.assert_order_released(await self.reserve(order_id))
        self.assertEqual(await self.available(), 20)

    async def test_release_of_unknown_order_blocks_a_late_reserve(self):
        order_id = uuid4()
        self.assert_released(await self.release(order_id), order_id)
        self.assert_order_released(await self.reserve(order_id))
        self.assertEqual(await self.available(), 20)

    async def test_stock_change_requires_release_of_active_reservations(self):
        order_id = uuid4()
        await self.reserve(order_id, quantity=3)
        self.assertEqual((await self.set_stock(1, 5)).status_code, 409)
        self.assertEqual(await self.available(), 17)
        self.assert_released(await self.release(order_id), order_id)
        self.assertEqual(await self.available(), 20)
        self.assertEqual((await self.set_stock(1, 5)).status_code, 200)
        self.assertEqual(await self.available(), 5)

    async def test_released_order_stays_blocked_after_stock_reset(self):
        order_id = uuid4()
        await self.reserve(order_id)
        await self.release(order_id)
        await self.set_stock(1, 20)
        self.assert_order_released(await self.reserve(order_id))
        self.assertEqual(await self.available(), 20)

    async def test_concurrent_repeats_release_once(self):
        order_id = uuid4()
        await self.reserve(uuid4(), quantity=5)
        await self.reserve(order_id, quantity=3)
        responses = await asyncio.gather(*(self.release(order_id) for _ in range(30)))
        self.assertEqual({response.status_code for response in responses}, {200})
        self.assertEqual(await self.available(), 15)

    async def test_racing_reserve_and_release_never_leak_tickets(self):
        orders = [uuid4() for _ in range(20)]
        responses = await asyncio.gather(*(
            call for order_id in orders
            for call in (self.reserve(order_id), self.release(order_id))
        ))
        self.assertTrue({response.status_code for response in responses} <= {200, 409})
        self.assertEqual(await self.available(), 20)

    async def test_release_survives_restart(self):
        order_id = uuid4()
        await self.reserve(order_id, quantity=3)
        _, restarted = await self.start_app()
        self.assert_released(await self.release(order_id, client=restarted), order_id)
        self.assertEqual(await self.available(), 20)

    async def test_busy_database_is_503(self):
        repository = self.app.state.inventory_service.repository
        error = sqlite3.OperationalError("database is locked")
        with patch.object(repository, "release", side_effect=error), self.assertLogs(level="ERROR"):
            response = await self.release(uuid4())
        self.assertEqual(
            (response.status_code, response.json()["detail"]["code"]),
            (503, "INVENTORY_UNAVAILABLE"),
        )

    async def test_invalid_order_id_is_422(self):
        self.assertEqual((await self.release("not-a-uuid")).status_code, 422)


if __name__ == "__main__":
    unittest.main()
