import sqlite3
import unittest
from unittest.mock import patch
from uuid import uuid4

from support import InventoryTestCase


class MetricsTests(InventoryTestCase):
    def sample(self, name, app=None, **labels):
        return (app or self.app).state.metrics.registry.get_sample_value(name, labels)

    def requests(self, method, route, status):
        return self.sample(
            "inventory_requests_total", method=method, route=route, http_status=str(status),
        )

    async def reserve(self, order_id, quantity=1):
        return await self.client.post("/inventory/reserve", json={
            "order_id": str(order_id), "event_id": 1, "quantity": quantity,
        })

    async def test_endpoint_serves_prometheus_text(self):
        await self.set_stock(1, 20)
        response = await self.client.get("/metrics")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("text/plain"))
        self.assertIn('inventory_available_tickets{event_id="1"} 20.0', response.text)

    async def test_requests_are_counted_by_route_template_and_status(self):
        await self.set_stock(1, 1)
        await self.reserve(uuid4())
        await self.reserve(uuid4())
        await self.client.get("/inventory/1")
        await self.client.get("/inventory/98")
        await self.client.get("/inventory/99")
        await self.client.get("/nothing/here")
        self.assertEqual(self.requests("POST", "/inventory/reserve", 200), 1)
        self.assertEqual(self.requests("POST", "/inventory/reserve", 409), 1)
        self.assertEqual(self.requests("GET", "/inventory/{event_id}", 200), 1)
        self.assertEqual(self.requests("GET", "/inventory/{event_id}", 404), 2)
        self.assertEqual(self.requests("GET", "unmatched", 404), 1)

    async def test_duration_is_observed_per_route(self):
        await self.set_stock(1, 1)
        count = self.sample(
            "inventory_request_duration_seconds_count", method="POST", route="/inventory/stock",
        )
        self.assertEqual(count, 1)

    async def test_failed_stock_read_keeps_the_other_metrics(self):
        await self.set_stock(1, 20)
        repository = self.app.state.metrics.repository
        error = sqlite3.OperationalError("disk I/O error")
        with patch.object(repository, "list_stock", side_effect=error), self.assertLogs(level="ERROR"):
            response = await self.client.get("/metrics")
        self.assertEqual(response.status_code, 200)
        self.assertIn("inventory_requests_total{", response.text)
        self.assertNotIn("inventory_available_tickets{", response.text)

    async def test_scrapes_are_not_counted(self):
        await self.client.get("/metrics")
        response = await self.client.get("/metrics")
        self.assertNotIn('route="/metrics"', response.text)

    async def test_stock_gauge_follows_reserve_and_release(self):
        await self.set_stock(1, 20)
        order_id = uuid4()
        await self.reserve(order_id, quantity=3)
        self.assertEqual(self.sample("inventory_available_tickets", event_id="1"), 17)
        await self.client.post("/inventory/release", json={"order_id": str(order_id)})
        self.assertEqual(self.sample("inventory_available_tickets", event_id="1"), 20)

    async def test_stock_gauge_is_correct_after_restart(self):
        await self.set_stock(1, 20)
        await self.reserve(uuid4(), quantity=4)
        restarted, _ = await self.start_app()
        self.assertEqual(
            self.sample("inventory_available_tickets", app=restarted, event_id="1"), 16,
        )


if __name__ == "__main__":
    unittest.main()
