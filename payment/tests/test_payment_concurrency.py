import asyncio
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

from main import create_app
from model.payment import Payment, PaymentCreate, PaymentStatus
from model.fault_configuration import FaultConfiguration
from repositories.payments_repository import PaymentAmountConflict, PaymentsRepository
from services.payments_service import PaymentsService


class ConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "payments.db"
        self.repository = PaymentsRepository(self.path)
        await asyncio.to_thread(self.repository.initialize)
        self.service = PaymentsService(self.repository)
        self.request = PaymentCreate(order_id=uuid4(), amount="40.00")
        self.tasks = []
        self.releases = []

    async def asyncTearDown(self):
        for release in self.releases:
            release.set()
        for task in self.tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.assertEqual(self.service.order_locks._entries, {})
        self.temp.cleanup()

    def spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.append(task)
        return task

    def gate(self, operation, error=None):
        entered = asyncio.Event()
        release = threading.Event()
        self.releases.append(release)
        loop = asyncio.get_running_loop()

        def blocked(*args):
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(5):
                raise TimeoutError("Test did not release operation")
            if error is not None:
                raise error
            return operation(*args)

        return blocked, entered, release

    async def references(self, count):
        async def wait():
            while True:
                entry = self.service.order_locks._entries.get(self.request.order_id)
                if entry is not None and entry.references == count:
                    return
                await asyncio.sleep(0)
        await asyncio.wait_for(wait(), 3)

    def attempts(self):
        with closing(sqlite3.connect(self.path)) as connection:
            return connection.execute("SELECT id, status FROM payment_attempts").fetchall()

    async def test_twenty_simultaneous_requests_have_one_success(self):
        results = await asyncio.wait_for(asyncio.gather(*(
            self.service.process(self.request) for _ in range(20)
        )), 5)
        self.assertEqual(sum(created for _, created in results), 1)
        self.assertTrue(all(payment == results[0][0] for payment, _ in results))
        self.assertEqual(len(self.attempts()), 1)

    async def test_conflicting_request_waits_then_preserves_original(self):
        blocked, entered, release = self.gate(self.repository.save_attempt)
        with patch.object(self.repository, "save_attempt", side_effect=blocked):
            first = self.spawn(self.service.process(self.request))
            await asyncio.wait_for(entered.wait(), 3)
            other = self.spawn(self.service.process(self.request.model_copy(update={"amount": "41.00"})))
            await self.references(2)
            release.set()
            payment, created = await first
            self.assertTrue(created)
            with self.assertRaises(PaymentAmountConflict):
                await other
        self.assertEqual(payment.amount, "40.00")
        self.assertEqual(len(self.attempts()), 1)

    async def test_different_order_can_finish_while_first_is_blocked(self):
        original = self.repository.associate_order
        blocked, entered, release = self.gate(original)

        def selectively_block(order_id, amount):
            if order_id == self.request.order_id:
                return blocked(order_id, amount)
            return original(order_id, amount)

        with patch.object(self.repository, "associate_order", side_effect=selectively_block):
            first = self.spawn(self.service.process(self.request))
            await asyncio.wait_for(entered.wait(), 3)
            second = await asyncio.wait_for(self.service.process(
                PaymentCreate(order_id=uuid4(), amount="20.00"),
            ), 3)
            self.assertTrue(second[1])
            self.assertFalse(first.done())
            release.set()
            await first

    async def test_cancelled_waiter_never_calls_repository(self):
        blocked, entered, release = self.gate(self.repository.save_attempt)
        with patch.object(self.repository, "associate_order", wraps=self.repository.associate_order) as associate:
            with patch.object(self.repository, "save_attempt", side_effect=blocked):
                first = self.spawn(self.service.process(self.request))
                await asyncio.wait_for(entered.wait(), 3)
                waiter = self.spawn(self.service.process(self.request))
                await self.references(2)
                waiter.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await waiter
                self.assertEqual(associate.call_count, 1)
                await self.references(1)
                release.set()
                await first

    async def test_cancelled_association_or_read_does_not_start_write(self):
        for operation in ("associate_order", "get_success"):
            with self.subTest(operation=operation):
                blocked, entered, release = self.gate(getattr(self.repository, operation))
                with patch.object(self.repository, operation, side_effect=blocked):
                    with patch.object(self.repository, "save_attempt", wraps=self.repository.save_attempt) as save:
                        task = self.spawn(self.service.process(self.request))
                        await asyncio.wait_for(entered.wait(), 3)
                        task.cancel()
                        release.set()
                        with self.assertRaises(asyncio.CancelledError):
                            await task
                        save.assert_not_called()
                self.assertEqual(self.attempts(), [])
                self.assertEqual(self.service.order_locks._entries, {})

    async def test_repeated_cancellation_holds_lock_until_commit(self):
        blocked, entered, release = self.gate(self.repository.save_attempt)
        with patch.object(self.repository, "save_attempt", side_effect=blocked):
            first = self.spawn(self.service.process(self.request))
            await asyncio.wait_for(entered.wait(), 3)
            first.cancel()
            second = self.spawn(self.service.process(self.request))
            await self.references(2)
            first.cancel()
            # A callback barrier allows the second cancellation to be delivered.
            barrier = asyncio.Event()
            asyncio.get_running_loop().call_soon(barrier.set)
            await barrier.wait()
            self.assertFalse(first.done())
            self.assertFalse(second.done())
            self.assertEqual(self.attempts(), [])
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await first
            payment, created = await second
        self.assertFalse(created)
        self.assertEqual(self.attempts(), [(str(payment.id), "SUCCESS")])

    async def test_error_during_cancellation_is_collected_and_logged(self):
        blocked, entered, release = self.gate(
            self.repository.save_attempt, sqlite3.OperationalError("write failed"),
        )
        with patch.object(self.repository, "save_attempt", side_effect=blocked):
            task = self.spawn(self.service.process(self.request))
            await asyncio.wait_for(entered.wait(), 3)
            task.cancel()
            release.set()
            with self.assertLogs("services.thread_operations", level="ERROR"):
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertEqual(self.attempts(), [])
        self.assertEqual(self.service.order_locks._entries, {})
        self.assertTrue((await self.service.process(self.request))[1])

    async def test_storage_error_releases_lock_for_retry(self):
        with patch.object(self.repository, "save_attempt", side_effect=OSError("write failed")):
            with self.assertRaises(OSError):
                await self.service.process(self.request)
        self.assertEqual(self.service.order_locks._entries, {})
        self.assertTrue((await self.service.process(self.request))[1])

    async def test_failed_history_allows_new_success(self):
        await asyncio.to_thread(self.repository.associate_order, self.request.order_id, "40.00")
        failed = Payment(id=uuid4(), order_id=self.request.order_id, amount="40.00",
                         status=PaymentStatus.FAILED, processed_at=datetime.now(timezone.utc))
        await asyncio.to_thread(self.repository.save_attempt, failed)
        payment, created = await self.service.process(self.request)
        self.assertTrue(created)
        self.assertNotEqual(payment.id, failed.id)
        self.assertCountEqual([status for _, status in self.attempts()], ["FAILED", "SUCCESS"])

    async def test_lost_response_and_restart_recover_same_success(self):
        original, _ = await self.service.process(self.request)
        fresh = PaymentsService(PaymentsRepository(self.path))
        payment, created = await fresh.process(self.request)
        self.assertFalse(created)
        self.assertEqual(payment, original)
        self.assertEqual(fresh.order_locks._entries, {})

    async def test_concurrent_http_requests_share_one_application(self):
        app = create_app(self.path)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://payment") as client:
                responses = await asyncio.wait_for(asyncio.gather(*(
                    client.post("/payments", json=self.request.model_dump(mode="json"))
                    for _ in range(20)
                )), 5)
            self.assertEqual([r.status_code for r in responses].count(201), 1)
            self.assertEqual([r.status_code for r in responses].count(200), 19)
            self.assertTrue(all(r.json() == responses[0].json() for r in responses))
            self.assertEqual(app.state.payments_service.order_locks._entries, {})
        self.assertEqual(len(self.attempts()), 1)

    async def test_concurrent_failures_are_serialized_and_distinct(self):
        self.service.fault_configuration.replace(FaultConfiguration(error_rate=1, delay_seconds=0))
        original = self.repository.save_attempt
        active = 0
        maximum = 0
        guard = threading.Lock()

        def tracked(payment):
            nonlocal active, maximum
            with guard:
                active += 1
                maximum = max(maximum, active)
            try:
                return original(payment)
            finally:
                with guard:
                    active -= 1

        with patch.object(self.repository, "save_attempt", side_effect=tracked):
            results = await asyncio.wait_for(asyncio.gather(*(
                self.service.process(self.request) for _ in range(10)
            )), 5)
        self.assertTrue(all(created and payment.status == PaymentStatus.FAILED for payment, created in results))
        self.assertEqual(len({payment.id for payment, _ in results}), 10)
        self.assertEqual(len(self.attempts()), 10)
        self.assertEqual(maximum, 1)

    async def test_configuration_change_preserves_current_attempt_and_updates_waiters(self):
        self.service.fault_configuration.replace(FaultConfiguration(error_rate=1, delay_seconds=0))
        blocked, entered, release = self.gate(self.repository.save_attempt)
        with patch.object(self.repository, "save_attempt", side_effect=blocked):
            first = self.spawn(self.service.process(self.request))
            await asyncio.wait_for(entered.wait(), 3)
            waiting = [self.spawn(self.service.process(self.request)) for _ in range(5)]
            await self.references(6)
            self.service.fault_configuration.replace(FaultConfiguration(error_rate=0, delay_seconds=0))
            release.set()
            failed, created = await first
            results = await asyncio.gather(*waiting)
        self.assertTrue(created)
        self.assertEqual(failed.status, PaymentStatus.FAILED)
        self.assertEqual(sum(created for _, created in results), 1)
        self.assertTrue(all(payment.status == PaymentStatus.SUCCESS for payment, _ in results))
        self.assertTrue(all(payment == results[0][0] for payment, _ in results))
        self.assertCountEqual([status for _, status in self.attempts()], ["FAILED", "SUCCESS"])


class WriteSerializationTests(unittest.TestCase):
    def test_application_session_reuses_then_closes_connection(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = PaymentsRepository(Path(directory) / "payments.db")
            repository.initialize()
            with repository.session():
                with repository._connection() as first:
                    with self.assertRaises(RuntimeError):
                        with repository._transaction(first):
                            first.execute("INSERT INTO payment_orders VALUES ('test', '1.00')")
                            raise RuntimeError("abort")
                with repository._connection() as second:
                    self.assertIs(first, second)
                    self.assertEqual(second.execute("SELECT COUNT(*) FROM payment_orders").fetchone()[0], 0)
            with self.assertRaises(sqlite3.ProgrammingError):
                first.execute("SELECT 1")

    def test_writers_queue_on_a_process_lock_instead_of_sqlite_busy_wait(self):
        # SQLite's busy handler is unfair: with 20 writers one request waited 3 s and
        # the Order circuit breaker (2 s limit) opened. Writers must wait on a lock.
        with tempfile.TemporaryDirectory() as directory:
            repository = PaymentsRepository(Path(directory) / "payments.db")
            repository.initialize()

            with repository._connection() as connection:
                with repository._transaction(connection):
                    self.assertTrue(repository._write_lock.locked())
                self.assertFalse(repository._write_lock.locked())

            with repository._connection() as connection:
                with self.assertRaises(RuntimeError):
                    with repository._transaction(connection):
                        raise RuntimeError("boom")
                self.assertFalse(repository._write_lock.locked())

    def test_concurrent_payments_all_complete(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = PaymentsRepository(Path(directory) / "payments.db")
            repository.initialize()
            order_ids = [uuid4() for _ in range(40)]
            errors = []

            def write(order_id):
                try:
                    repository.associate_order(order_id, "10.00")
                except Exception as error:  # pragma: no cover - failure path
                    errors.append(error)

            threads = [threading.Thread(target=write, args=(order_id,)) for order_id in order_ids]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

            self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
