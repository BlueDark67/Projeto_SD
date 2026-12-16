import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import storage
from models.order import OrderResponse, OrderStatus
from services.saga_recovery import recover_unknown_payments
from services.saga_storage import (
    SagaState,
    create_saga,
    get_saga,
    transition_saga,
)


class PaymentRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "orders.db")
        self.path_patch = patch.object(storage, "DATABASE_PATH", self.db_path)
        self.path_patch.start()
        self.order = OrderResponse(
            order_id=uuid4(), customer_id=uuid4(), event_id=1,
            quantity=2, email="payment-recovery@example.com",
            created_at=datetime.now(timezone.utc),
            total_amount=Decimal("20.00"), status=OrderStatus.PENDING,
        )
        storage.save_order(self.order)
        create_saga(self.order.order_id)
        self.advance(SagaState.RESERVED)
        self.advance(SagaState.PAYMENT_PENDING)
        self.advance(SagaState.PAYMENT_UNKNOWN)

    def tearDown(self):
        keeper = storage._keeper_connections.pop(self.db_path, None)
        if keeper is not None:
            keeper.close()
        storage._initialized_paths.discard(self.db_path)
        self.path_patch.stop()
        self.temp_dir.cleanup()

    def set_age(self, seconds):
        stamp = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
        with closing(storage._connect()) as connection, connection:
            connection.execute(
                "UPDATE saga_transactions SET updated_at=? WHERE order_id=?",
                (stamp, str(self.order.order_id)),
            )

    def advance(self, new_state):
        current = SagaState(get_saga(self.order.order_id)["state"])
        transition_saga(self.order.order_id, current, new_state)
        self.set_age(300)

    def saga_state(self):
        return get_saga(self.order.order_id)["state"]

    def order_status(self):
        return storage.get_order(self.order.order_id).status

    def lookup(self, status, payment=None, code=200, order_id=None):
        return httpx.Response(
            code,
            json={
                "order_id": str(order_id or self.order.order_id),
                "status": status,
                "payment": payment,
            },
            request=httpx.Request("GET", "http://payment:8004/payments/orders/x"),
        )

    def success_payment(self, amount="20.00"):
        return {
            "id": str(uuid4()),
            "order_id": str(self.order.order_id),
            "amount": amount,
            "status": "SUCCESS",
            "processed_at": "2026-12-11T10:00:00Z",
        }

    def released(self):
        return httpx.Response(
            200,
            json={"order_id": str(self.order.order_id), "status": "RELEASED"},
            request=httpx.Request("POST", "http://inventory:8005/inventory/release"),
        )

    async def run_recovery(self, lookup_result, release_result=None):
        with patch(
            "services.saga_recovery.get_payment_status",
            new_callable=AsyncMock,
            **lookup_result,
        ) as get_status, patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            return_value=release_result or self.released(),
        ) as release:
            result = await recover_unknown_payments()
        return result, get_status, release

    async def test_success_completes_saga_and_queues_event(self):
        result, _, release = await self.run_recovery(
            {"return_value": self.lookup("SUCCESS", self.success_payment())}
        )

        self.assertEqual(result["recovered"], 1)
        self.assertEqual(self.saga_state(), SagaState.COMPLETED.value)
        self.assertEqual(self.order_status(), OrderStatus.CONFIRMED)
        self.assertEqual(len(storage.get_pending_outbox_events()), 1)
        release.assert_not_awaited()

    async def test_failed_keeps_saga_pending_and_does_not_release(self):
        result, _, release = await self.run_recovery(
            {"return_value": self.lookup("FAILED", {**self.success_payment(), "status": "FAILED"})}
        )

        self.assertEqual(result["recovered"], 0)
        self.assertEqual(result["skipped"], 1)
        release.assert_not_awaited()
        self.assertEqual(self.saga_state(), SagaState.PAYMENT_UNKNOWN.value)
        self.assertEqual(self.order_status(), OrderStatus.PENDING)
        self.assertEqual(storage.get_pending_outbox_events(), [])

    async def test_not_found_keeps_saga_pending_and_does_not_release(self):
        result, _, release = await self.run_recovery(
            {"return_value": self.lookup("NOT_FOUND")}
        )

        self.assertEqual(result["recovered"], 0)
        self.assertEqual(result["skipped"], 1)
        release.assert_not_awaited()
        self.assertEqual(self.saga_state(), SagaState.PAYMENT_UNKNOWN.value)
        self.assertEqual(self.order_status(), OrderStatus.PENDING)

    async def test_not_found_then_success_confirms_without_releasing(self):
        with patch(
            "services.saga_recovery.get_payment_status",
            new_callable=AsyncMock,
            side_effect=[
                self.lookup("NOT_FOUND"),
                self.lookup("SUCCESS", self.success_payment()),
            ],
        ), patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
        ) as release:
            first = await recover_unknown_payments()
            second = await recover_unknown_payments()

        self.assertEqual(first["skipped"], 1)
        self.assertEqual(second["recovered"], 1)
        self.assertEqual(self.saga_state(), SagaState.COMPLETED.value)
        self.assertEqual(self.order_status(), OrderStatus.CONFIRMED)
        self.assertEqual(len(storage.get_pending_outbox_events()), 1)
        release.assert_not_awaited()

    async def test_stale_payment_pending_after_restart_is_resolved(self):
        with closing(storage._connect()) as connection, connection:
            connection.execute(
                "UPDATE saga_transactions SET state=? WHERE order_id=?",
                (SagaState.PAYMENT_PENDING.value, str(self.order.order_id)),
            )

        result, _, _ = await self.run_recovery(
            {"return_value": self.lookup("SUCCESS", self.success_payment())}
        )

        self.assertEqual(result["recovered"], 1)
        self.assertEqual(self.saga_state(), SagaState.COMPLETED.value)

    async def test_processing_keeps_state_without_release(self):
        result, _, release = await self.run_recovery(
            {"return_value": self.lookup("PROCESSING")}
        )

        self.assertEqual(result["recovered"], 0)
        self.assertEqual(result["skipped"], 1)
        release.assert_not_awaited()
        self.assertEqual(self.saga_state(), SagaState.PAYMENT_UNKNOWN.value)
        self.assertEqual(self.order_status(), OrderStatus.PENDING)

    async def test_network_error_keeps_state_without_release(self):
        result, _, release = await self.run_recovery(
            {"side_effect": httpx.ConnectError("down")}
        )

        self.assertEqual(result["failed"], 1)
        release.assert_not_awaited()
        self.assertEqual(self.saga_state(), SagaState.PAYMENT_UNKNOWN.value)

    async def test_http_error_keeps_state_without_release(self):
        result, _, release = await self.run_recovery(
            {"return_value": self.lookup("NOT_FOUND", code=500)}
        )

        self.assertEqual(result["failed"], 1)
        release.assert_not_awaited()
        self.assertEqual(self.saga_state(), SagaState.PAYMENT_UNKNOWN.value)

    async def test_success_for_a_different_amount_is_not_trusted(self):
        result, _, release = await self.run_recovery(
            {"return_value": self.lookup("SUCCESS", self.success_payment("99.00"))}
        )

        self.assertEqual(result["failed"], 1)
        release.assert_not_awaited()
        self.assertEqual(self.saga_state(), SagaState.PAYMENT_UNKNOWN.value)
        self.assertEqual(self.order_status(), OrderStatus.PENDING)

    async def test_lookup_for_another_order_is_not_trusted(self):
        result, _, release = await self.run_recovery(
            {"return_value": self.lookup("NOT_FOUND", order_id=uuid4())}
        )

        self.assertEqual(result["failed"], 1)
        release.assert_not_awaited()
        self.assertEqual(self.saga_state(), SagaState.PAYMENT_UNKNOWN.value)

    async def test_recent_saga_is_left_alone(self):
        self.set_age(1)

        result, get_status, release = await self.run_recovery(
            {"return_value": self.lookup("NOT_FOUND")}
        )

        self.assertEqual(result["pending_found"], 0)
        get_status.assert_not_awaited()
        release.assert_not_awaited()
        self.assertEqual(self.saga_state(), SagaState.PAYMENT_UNKNOWN.value)

    async def test_not_found_does_not_attempt_release_even_if_inventory_unavailable(self):
        unavailable = httpx.Response(
            503,
            json={"detail": {"code": "INVENTORY_UNAVAILABLE"}},
            request=httpx.Request("POST", "http://inventory:8005/inventory/release"),
        )

        result, _, _ = await self.run_recovery(
            {"return_value": self.lookup("NOT_FOUND")},
            release_result=unavailable,
        )

        self.assertEqual(result["recovered"], 0)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(self.saga_state(), SagaState.PAYMENT_UNKNOWN.value)
        self.assertEqual(self.order_status(), OrderStatus.PENDING)

    async def test_never_posts_a_payment(self):
        with patch(
            "clients.payment_client.create_payment", new_callable=AsyncMock,
        ) as create, patch(
            "clients.payment_service.create_payment", new_callable=AsyncMock,
        ) as create_via_service:
            await self.run_recovery({"return_value": self.lookup("NOT_FOUND")})

        create.assert_not_awaited()
        create_via_service.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
