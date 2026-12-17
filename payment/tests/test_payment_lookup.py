import asyncio
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from main import create_app
from model.fault_configuration import FaultConfiguration
from model.payment import PaymentCreate, PaymentLookupStatus


class LookupHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "payments.db"
        self.app = create_app(self.path)
        self.client = self.enterContext(TestClient(self.app))
        self.request = {"order_id": str(uuid4()), "amount": "40.00"}

    def count(self, table):
        with closing(sqlite3.connect(self.path)) as connection:
            return connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def lookup(self, order_id=None):
        return self.client.get(f"/payments/orders/{order_id or self.request['order_id']}")

    def cancel(self):
        response = self.client.post(f"/payments/orders/{self.request['order_id']}/cancel")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_cancel_before_first_charge_survives_restart(self):
        expected = {"order_id": self.request["order_id"], "status": "CANCELLED", "payment": None}
        self.assertEqual(self.cancel(), expected)
        self.assertEqual(self.cancel(), expected)
        with TestClient(create_app(self.path)) as restarted:
            late = restarted.post("/payments", json=self.request)
        self.assertEqual(late.status_code, 409)
        self.assertEqual(late.json()["detail"]["code"], "PAYMENT_CANCELLED")
        self.assertEqual(self.count("payment_attempts"), 0)

    def test_committed_charge_wins_over_cancellation(self):
        paid = self.client.post("/payments", json=self.request)
        self.assertEqual(self.cancel(), {
            "order_id": self.request["order_id"], "status": "SUCCESS", "payment": paid.json(),
        })
        self.assertEqual(self.count("payment_cancellations"), 0)

    def test_cancel_after_failed_attempt_blocks_late_retry(self):
        self.client.post("/payments/configure-faults", json={"error_rate": 1, "delay_seconds": 0})
        self.assertEqual(self.client.post("/payments", json=self.request).status_code, 500)
        self.assertEqual(self.cancel()["status"], "CANCELLED")
        self.client.post("/payments/configure-faults", json={"error_rate": 0, "delay_seconds": 0})
        self.assertEqual(self.client.post("/payments", json=self.request).status_code, 409)
        self.assertEqual(self.count("payment_attempts"), 1)

    def test_unknown_order_is_not_found_and_creates_nothing(self):
        response = self.lookup()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "order_id": self.request["order_id"], "status": "NOT_FOUND", "payment": None,
        })
        self.assertEqual(self.count("payment_orders"), 0)
        self.assertEqual(self.count("payment_attempts"), 0)

    def test_success_matches_post_body(self):
        created = self.client.post("/payments", json=self.request)
        response = self.lookup()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "order_id": self.request["order_id"], "status": "SUCCESS", "payment": created.json(),
        })

    def test_failed_then_success_after_retry(self):
        self.client.post("/payments/configure-faults", json={"error_rate": 1, "delay_seconds": 0})
        failed = self.client.post("/payments", json=self.request)
        self.assertEqual(failed.status_code, 500)
        body = self.lookup().json()
        self.assertEqual(body["status"], "FAILED")
        self.assertEqual(body["payment"], failed.json())

        self.client.post("/payments/configure-faults", json={"error_rate": 0, "delay_seconds": 0})
        success = self.client.post("/payments", json=self.request)
        self.assertEqual(self.lookup().json()["status"], "SUCCESS")
        self.assertEqual(self.lookup().json()["payment"], success.json())

    def test_lookup_does_not_touch_metrics_or_attempts(self):
        self.client.post("/payments", json=self.request)
        before = self.client.get("/metrics").text
        for _ in range(3):
            self.lookup()
            self.lookup(uuid4())
        self.assertEqual(self.client.get("/metrics").text, before)
        self.assertEqual(self.count("payment_attempts"), 1)

    def test_associated_order_without_attempt_is_not_found_after_restart(self):
        order_id = uuid4()
        self.app.state.payments_service.repository.associate_order(order_id, "40.00")
        with TestClient(create_app(self.path)) as restarted:
            response = restarted.get(f"/payments/orders/{order_id}")
        self.assertEqual(response.json()["status"], "NOT_FOUND")

    def test_invalid_uuid_is_422(self):
        self.assertEqual(self.client.get("/payments/orders/not-a-uuid").status_code, 422)

    def test_storage_error_is_500(self):
        repository = self.app.state.payments_service.repository
        with patch.object(repository, "get_success", side_effect=sqlite3.OperationalError("down")):
            response = self.lookup()
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), {"detail": "Payment storage unavailable"})


class LookupProcessingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "payments.db"
        self.app = create_app(self.path)
        self.lifespan = self.app.router.lifespan_context(self.app)
        await self.lifespan.__aenter__()
        self.service = self.app.state.payments_service
        self.request = PaymentCreate(order_id=uuid4(), amount="40.00")
        self.service.fault_configuration.replace(FaultConfiguration(error_rate=0, delay_seconds=5))
        self.entered, self.release = asyncio.Event(), asyncio.Event()

        async def sleep(seconds):
            self.entered.set()
            await self.release.wait()

        self.service._sleep = AsyncMock(side_effect=sleep)

    async def asyncTearDown(self):
        self.release.set()
        await self.lifespan.__aexit__(None, None, None)
        self.temp.cleanup()

    async def test_processing_while_a_delayed_post_is_in_progress(self):
        task = asyncio.create_task(self.service.process(self.request))
        await asyncio.wait_for(self.entered.wait(), 3)
        during = await self.service.lookup(self.request.order_id)
        self.assertEqual(during.status, PaymentLookupStatus.PROCESSING)
        self.assertIsNone(during.payment)

        self.release.set()
        await task
        after = await self.service.lookup(self.request.order_id)
        self.assertEqual(after.status, PaymentLookupStatus.SUCCESS)
        self.assertEqual(self.service.order_locks._entries, {})

    async def test_cancel_while_charge_is_in_flight(self):
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://payment") as client:
            task = asyncio.create_task(client.post("/payments", json=self.request.model_dump(mode="json")))
            await asyncio.wait_for(self.entered.wait(), 3)
            decision = await client.post(f"/payments/orders/{self.request.order_id}/cancel")
            self.release.set()
            late = await task
        self.assertEqual(decision.json()["status"], "CANCELLED")
        self.assertEqual(late.status_code, 409)
        self.assertIsNone(self.service.repository.get_success(self.request.order_id))

    async def test_lookup_over_asgi_while_processing(self):
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://payment") as client:
            task = asyncio.create_task(client.post("/payments", json={
                "order_id": str(self.request.order_id), "amount": "40.00",
            }))
            await asyncio.wait_for(self.entered.wait(), 3)
            response = await client.get(f"/payments/orders/{self.request.order_id}")
            self.assertEqual(response.json()["status"], "PROCESSING")
            self.release.set()
            await task


if __name__ == "__main__":
    unittest.main()
