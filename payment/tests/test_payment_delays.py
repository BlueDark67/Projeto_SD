import asyncio
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

from main import create_app
from model.fault_configuration import FaultConfiguration
from model.payment import PaymentCreate, PaymentStatus
from repositories.payments_repository import PaymentAmountConflict, PaymentsRepository
from services.payments_service import PaymentsService


class DelayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "payments.db"
        self.app = create_app(self.path)
        self.lifespan = self.app.router.lifespan_context(self.app)
        await self.lifespan.__aenter__()
        self.service = self.app.state.payments_service
        self.request = PaymentCreate(order_id=uuid4(), amount="40.00")
        self.tasks = []
        self.releases = []

    async def asyncTearDown(self):
        for event in self.releases:
            event.set()
        for task in self.tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.assertEqual(self.service.order_locks._entries, {})
        await self.lifespan.__aexit__(None, None, None)
        self.temp.cleanup()

    def configure(self, rate=0, delay=0):
        self.service.fault_configuration.replace(FaultConfiguration(
            error_rate=rate, delay_seconds=delay,
        ))

    def spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.append(task)
        return task

    def gate_sleep(self):
        entered, release = asyncio.Event(), asyncio.Event()
        self.releases.append(release)

        async def sleep(seconds):
            entered.set()
            await release.wait()

        mock = AsyncMock(side_effect=sleep)
        self.service._sleep = mock
        return mock, entered, release

    async def wait_for_waiter(self):
        async def wait():
            while self.service.order_locks._entries[self.request.order_id].references < 2:
                await asyncio.sleep(0)
        await asyncio.wait_for(wait(), 3)

    def attempts(self):
        with closing(sqlite3.connect(self.path)) as connection:
            return connection.execute("SELECT status FROM payment_attempts ORDER BY rowid").fetchall()

    async def test_zero_delay_does_not_call_sleep(self):
        self.service._sleep = AsyncMock(side_effect=AssertionError("Unexpected sleep"))
        payment, created = await self.service.process(self.request)
        self.assertTrue(created)
        self.assertEqual(payment.status, PaymentStatus.SUCCESS)
        self.service._sleep.assert_not_awaited()

    async def test_both_outcomes_wait_once_before_commit(self):
        for rate, delay, status in ((0, 10, "SUCCESS"), (1, 0.25, "FAILED")):
            with self.subTest(rate=rate, delay=delay):
                self.configure(rate, delay)
                sleep, entered, release = self.gate_sleep()
                before = list(self.attempts())
                task = self.spawn(self.service.process(PaymentCreate(order_id=uuid4(), amount="40.00")))
                await asyncio.wait_for(entered.wait(), 3)
                self.assertFalse(task.done())
                self.assertEqual(self.attempts(), before)
                release.set()
                payment, created = await task
                self.assertTrue(created)
                self.assertEqual(payment.status.value, status)
                sleep.assert_awaited_once_with(delay)
                self.assertEqual(len(self.attempts()), len(before) + 1)

    async def test_processed_timestamp_is_created_after_wait(self):
        self.configure(delay=10)
        _, entered, release = self.gate_sleep()
        timestamp = datetime(2026, 11, 17, 15, 30, 0, 123456, tzinfo=timezone.utc)
        with patch("services.payments_service.datetime") as clock:
            clock.now.return_value = timestamp
            task = self.spawn(self.service.process(self.request))
            await asyncio.wait_for(entered.wait(), 3)
            clock.now.assert_not_called()
            release.set()
            payment, _ = await task
            clock.now.assert_called_once_with(timezone.utc)
        self.assertEqual(payment.processed_at, timestamp)

    async def test_recovered_success_and_conflict_do_not_sleep(self):
        original, _ = await self.service.process(self.request)
        self.configure(1, 10)
        self.service._sleep = AsyncMock(side_effect=AssertionError("Unexpected sleep"))
        recovered, created = await self.service.process(self.request)
        self.assertFalse(created)
        self.assertEqual(recovered, original)
        with self.assertRaises(PaymentAmountConflict):
            await self.service.process(self.request.model_copy(update={"amount": "41.00"}))
        self.service._sleep.assert_not_awaited()

    async def test_duplicate_waits_and_recovers_without_second_delay(self):
        self.configure(delay=10)
        sleep, entered, release = self.gate_sleep()
        first = self.spawn(self.service.process(self.request))
        await asyncio.wait_for(entered.wait(), 3)
        second = self.spawn(self.service.process(self.request))
        await self.wait_for_waiter()
        self.assertFalse(second.done())
        sleep.assert_awaited_once_with(10)
        release.set()
        original, created = await first
        recovered, duplicate_created = await second
        self.assertTrue(created)
        self.assertFalse(duplicate_created)
        self.assertEqual(recovered, original)
        self.assertEqual(self.attempts(), [("SUCCESS",)])
        sleep.assert_awaited_once_with(10)

    async def test_reset_preserves_current_attempt_and_updates_waiter(self):
        self.configure(1, 10)
        sleep, entered, release = self.gate_sleep()
        first = self.spawn(self.service.process(self.request))
        await asyncio.wait_for(entered.wait(), 3)
        second = self.spawn(self.service.process(self.request))
        await self.wait_for_waiter()
        self.configure(0, 0)
        self.assertFalse(first.done())
        self.assertFalse(second.done())
        release.set()
        failed, _ = await first
        success, _ = await second
        self.assertEqual(failed.status, PaymentStatus.FAILED)
        self.assertEqual(success.status, PaymentStatus.SUCCESS)
        self.assertNotEqual(failed.id, success.id)
        sleep.assert_awaited_once_with(10)
        self.assertEqual(self.attempts(), [("FAILED",), ("SUCCESS",)])

    async def test_cancel_during_sleep_keeps_association_without_final_attempt(self):
        self.configure(delay=10)
        _, entered, _ = self.gate_sleep()
        task = self.spawn(self.service.process(self.request))
        await asyncio.wait_for(entered.wait(), 3)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.attempts(), [])
        self.assertEqual(self.service.order_locks._entries, {})
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute("SELECT order_id, amount FROM payment_orders").fetchall(),
                             [(str(self.request.order_id), "40.00")])
        self.configure(0, 0)
        result, created = await self.service.process(self.request)
        self.assertTrue(created)
        self.assertEqual(result.status, PaymentStatus.SUCCESS)

    async def test_no_transaction_is_held_while_sleeping(self):
        self.configure(delay=10)
        _, entered, release = self.gate_sleep()
        task = self.spawn(self.service.process(self.request))
        await asyncio.wait_for(entered.wait(), 3)
        # A separate writer can begin immediately while the first request waits.
        with closing(sqlite3.connect(self.path, timeout=0)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT INTO payment_orders VALUES (?, ?)", (str(uuid4()), "20.00"))
            connection.commit()
        release.set()
        await task

    async def test_configuration_and_other_purchase_remain_responsive(self):
        self.configure(delay=10)
        _, entered, release = self.gate_sleep()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://payment") as client:
            first = self.spawn(client.post("/payments", json=self.request.model_dump(mode="json")))
            await asyncio.wait_for(entered.wait(), 3)
            response = await asyncio.wait_for(client.post("/payments/configure-faults", json={
                "error_rate": 0, "delay_seconds": 0,
            }), 3)
            self.assertEqual(response.status_code, 200)
            self.assertEqual((await client.get("/")).status_code, 200)
            other = await asyncio.wait_for(client.post("/payments", json={
                "order_id": str(uuid4()), "amount": "20.00",
            }), 3)
            self.assertEqual(other.status_code, 201)
            self.assertFalse(first.done())
            release.set()
            self.assertEqual((await first).status_code, 201)

    async def test_invalid_http_request_does_not_start_delay(self):
        self.configure(delay=10)
        self.service._sleep = AsyncMock(side_effect=AssertionError("Unexpected sleep"))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://payment") as client:
            response = await client.post("/payments", json={"amount": "40.00"})
        self.assertEqual(response.status_code, 422)
        self.service._sleep.assert_not_awaited()

    async def test_client_timeout_without_handler_cancel_recovers_result(self):
        self.configure(delay=10)
        _, entered, release = self.gate_sleep()
        task = self.spawn(self.service.process(self.request))
        await asyncio.wait_for(entered.wait(), 3)
        with self.assertRaises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(task), timeout=0)
        self.assertFalse(task.done())
        release.set()
        original, _ = await task
        recovered, created = await self.service.process(self.request)
        self.assertFalse(created)
        self.assertEqual(recovered, original)
        self.assertEqual(self.attempts(), [("SUCCESS",)])

    async def test_sleep_source_can_be_injected(self):
        sleeper = AsyncMock()
        service = PaymentsService(PaymentsRepository(self.path), sleep_source=sleeper)
        service.fault_configuration.replace(FaultConfiguration(error_rate=0, delay_seconds=0.125))
        await service.process(self.request)
        sleeper.assert_awaited_once_with(0.125)
        self.assertEqual(service.order_locks._entries, {})


if __name__ == "__main__":
    unittest.main()
