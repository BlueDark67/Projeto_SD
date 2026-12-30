import asyncio
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch
from uuid import uuid4

from support import InventoryTestCase


class ReserveTests(InventoryTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.set_stock(1, 20)

    async def reserve(self, order_id, event_id=1, quantity=1, client=None):
        return await (client or self.client).post("/inventory/reserve", json={
            "order_id": str(order_id), "event_id": event_id, "quantity": quantity,
        })

    def reservations(self):
        with closing(sqlite3.connect(self.path)) as connection:
            return connection.execute("SELECT COUNT(*) FROM reservations").fetchone()[0]

    def assert_refused(self, response, status, code):
        self.assertEqual((response.status_code, response.json()["detail"]["code"]), (status, code))

    async def test_reserve_decrements_stock(self):
        order_id = uuid4()
        response = await self.reserve(order_id, quantity=2)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "order_id": str(order_id), "event_id": 1, "quantity": 2, "status": "RESERVED",
        })
        self.assertEqual(await self.available(), 18)

    async def test_insufficient_stock_reserves_nothing(self):
        response = await self.reserve(uuid4(), quantity=21)
        self.assert_refused(response, 409, "INSUFFICIENT_STOCK")
        self.assertEqual(await self.available(), 20)
        self.assertEqual(self.reservations(), 0)

    async def test_concurrent_reservations_reuse_the_open_connection(self):
        with patch("repositories.inventory_repository.sqlite3.connect", wraps=sqlite3.connect) as connect:
            results = await asyncio.gather(*(self.reserve(uuid4()) for _ in range(4)))
            self.assertEqual([r.status_code for r in results], [200] * 4)
            self.assertEqual(await self.available(), 16)
            connect.assert_not_called()

    async def test_unknown_event_is_404(self):
        response = await self.reserve(uuid4(), event_id=99)
        self.assert_refused(response, 404, "EVENT_NOT_FOUND")

    async def test_repeating_a_reservation_does_not_decrement_again(self):
        order_id = uuid4()
        first = await self.reserve(order_id, quantity=2)
        second = await self.reserve(order_id, quantity=2)
        self.assertEqual((second.status_code, second.json()), (200, first.json()))
        self.assertEqual(await self.available(), 18)

    async def test_reusing_order_id_with_other_data_is_a_conflict(self):
        await self.set_stock(2, 5)
        order_id = uuid4()
        await self.reserve(order_id)
        for event_id, quantity in ((1, 2), (2, 1)):
            with self.subTest(event_id=event_id, quantity=quantity):
                response = await self.reserve(order_id, event_id=event_id, quantity=quantity)
                self.assert_refused(response, 409, "ORDER_ID_CONFLICT")
        self.assertEqual((await self.available(1), await self.available(2)), (19, 5))

    async def test_fifty_concurrent_orders_for_twenty_tickets(self):
        responses = await asyncio.gather(*(self.reserve(uuid4()) for _ in range(50)))
        codes = [response.status_code for response in responses]
        self.assertEqual((codes.count(200), codes.count(409)), (20, 30))
        self.assertEqual(await self.available(), 0)
        self.assertEqual(self.reservations(), 20)

    async def test_fifty_concurrent_repeats_reserve_once(self):
        order_id = uuid4()
        responses = await asyncio.gather(*(self.reserve(order_id) for _ in range(50)))
        self.assertEqual({response.status_code for response in responses}, {200})
        self.assertEqual(await self.available(), 19)
        self.assertEqual(self.reservations(), 1)

    async def test_repeat_after_restart_does_not_decrement_again(self):
        order_id = uuid4()
        await self.reserve(order_id)
        _, restarted = await self.start_app()
        response = await self.reserve(order_id, client=restarted)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(await self.available(), 19)

    async def test_stock_reset_cannot_resell_the_last_ticket(self):
        await self.set_stock(1, 1)
        order_id = uuid4()
        self.assertEqual((await self.reserve(order_id)).status_code, 200)
        self.assert_refused(await self.set_stock(1, 1), 409, "STOCK_IN_USE")
        self.assert_refused(await self.reserve(uuid4()), 409, "INSUFFICIENT_STOCK")
        self.assertEqual((await self.reserve(order_id)).status_code, 200)
        self.assertEqual(await self.available(), 0)

    async def test_concurrent_stock_updates_cannot_reopen_sold_tickets(self):
        responses = await asyncio.gather(*(
            call for _ in range(30)
            for call in (self.reserve(uuid4()), self.set_stock(1, 20))
        ))
        self.assertEqual(sum(r.status_code == 200 for r in responses[::2]), 20)
        self.assertEqual(self.reservations(), 20)
        self.assertEqual(await self.available(), 0)

    async def test_busy_database_is_503(self):
        repository = self.app.state.inventory_service.repository
        error = sqlite3.OperationalError("database is locked")
        with patch.object(repository, "reserve", side_effect=error), self.assertLogs(level="ERROR"):
            response = await self.reserve(uuid4())
        self.assert_refused(response, 503, "INVENTORY_UNAVAILABLE")

    async def test_invalid_requests_are_422(self):
        for order_id, quantity in ((uuid4(), 0), (uuid4(), 2147483648), ("not-a-uuid", 1)):
            with self.subTest(order_id=order_id, quantity=quantity):
                response = await self.reserve(order_id, quantity=quantity)
                self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
