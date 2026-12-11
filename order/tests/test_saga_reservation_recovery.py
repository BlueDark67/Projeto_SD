import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from uuid import uuid4

import storage
from models.order import OrderResponse, OrderStatus
from services.saga_storage import (
    SagaState, create_saga, get_saga, transition_saga,
)
from services.saga_recovery import recover_interrupted_reservations
from services.saga_orchestrator import PaymentResultUnknown


class ReservationRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "orders.db")
        self.path_patch = patch.object(storage, "DATABASE_PATH", self.db_path)
        self.path_patch.start()
        self.order = OrderResponse(
            order_id=uuid4(), customer_id=uuid4(), event_id=90001,
            quantity=1, email="recovery@example.com",
            created_at=datetime.now(timezone.utc),
            total_amount=Decimal("10.00"), status=OrderStatus.PENDING,
        )
        storage.save_order(self.order)
        create_saga(self.order.order_id)
        self.set_stale()

    def tearDown(self):
        keeper = storage._keeper_connections.pop(self.db_path, None)
        if keeper is not None:
            keeper.close()
        storage._initialized_paths.discard(self.db_path)
        self.path_patch.stop()
        self.temp_dir.cleanup()

    def set_stale(self):
        with storage._connect() as conn:
            conn.execute(
                "UPDATE saga_transactions SET updated_at=? WHERE order_id=?",
                ((datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
                 str(self.order.order_id)),
            )

    def change_state(self, new_state):
        current = SagaState(get_saga(self.order.order_id)["state"])
        transition_saga(self.order.order_id, current, new_state)
        self.set_stale()

    async def test_reserve_pending_recovers_once(self):
        with patch("services.saga_recovery.reserve_for_saga", new_callable=AsyncMock) as reserve, \
             patch("services.saga_recovery.process_payment_for_saga", new_callable=AsyncMock) as pay:
            result = await recover_interrupted_reservations()
        self.assertEqual(result["recovered"], 1)
        reserve.assert_awaited_once()
        pay.assert_awaited_once()

    async def test_reservation_unknown_retries_same_order(self):
        self.change_state(SagaState.RESERVATION_UNKNOWN)
        self.set_age(120)  # desatualizada, mas abaixo do limite de abandono
        with patch("services.saga_recovery.reserve_for_saga", new_callable=AsyncMock) as reserve, \
             patch("services.saga_recovery.process_payment_for_saga", new_callable=AsyncMock) as pay:
            result = await recover_interrupted_reservations()
        self.assertEqual(result["recovered"], 1)
        self.assertEqual(reserve.await_args.args[0].order_id, self.order.order_id)
        pay.assert_awaited_once()

    def set_age(self, seconds):
        from contextlib import closing
        stamp = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
        with closing(storage._connect()) as conn, conn:
            conn.execute(
                "UPDATE saga_transactions SET updated_at=? WHERE order_id=?",
                (stamp, str(self.order.order_id)),
            )

    async def test_reservation_unknown_gives_up_after_limit(self):
        self.change_state(SagaState.RESERVATION_UNKNOWN)
        self.set_age(3600)
        released = httpx.Response(
            200,
            json={"order_id": str(self.order.order_id), "status": "RELEASED"},
            request=httpx.Request("POST", "http://inventory:8005/inventory/release"),
        )
        with patch("services.saga_recovery.reserve_for_saga", new_callable=AsyncMock) as reserve, \
             patch("services.saga_recovery.process_payment_for_saga", new_callable=AsyncMock) as pay, \
             patch("services.saga_orchestrator.release_inventory", new_callable=AsyncMock,
                   return_value=released) as release:
            result = await recover_interrupted_reservations()
        self.assertEqual(result["recovered"], 1)
        reserve.assert_not_awaited()
        pay.assert_not_awaited()
        release.assert_awaited_once_with(self.order.order_id)
        self.assertEqual(get_saga(self.order.order_id)["state"], SagaState.ABORTED.value)
        self.assertEqual(storage.get_order(self.order.order_id).status, OrderStatus.FAILED)

    async def test_reserved_skips_re_reservation(self):
        self.change_state(SagaState.RESERVED)
        with patch("services.saga_recovery.reserve_for_saga", new_callable=AsyncMock) as reserve, \
             patch("services.saga_recovery.process_payment_for_saga", new_callable=AsyncMock) as pay:
            result = await recover_interrupted_reservations()
        self.assertEqual(result["recovered"], 1)
        reserve.assert_not_awaited()
        pay.assert_awaited_once()

    async def test_payment_pending_never_recharged(self):
        self.change_state(SagaState.RESERVED)
        self.change_state(SagaState.PAYMENT_PENDING)
        with patch("services.saga_recovery.reserve_for_saga", new_callable=AsyncMock) as reserve, \
             patch("services.saga_recovery.process_payment_for_saga", new_callable=AsyncMock) as pay:
            result = await recover_interrupted_reservations()
        self.assertEqual(result["pending_found"], 0)
        reserve.assert_not_awaited()
        pay.assert_not_awaited()

    async def test_payment_unknown_never_recharged(self):
        self.change_state(SagaState.RESERVED)
        self.change_state(SagaState.PAYMENT_PENDING)
        self.change_state(SagaState.PAYMENT_UNKNOWN)
        with patch("services.saga_recovery.process_payment_for_saga", new_callable=AsyncMock) as pay:
            result = await recover_interrupted_reservations()
        self.assertEqual(result["pending_found"], 0)
        pay.assert_not_awaited()

    async def test_recent_order_not_recovered(self):
        with storage._connect() as conn:
            conn.execute(
                "UPDATE saga_transactions SET updated_at=? WHERE order_id=?",
                (datetime.now(timezone.utc).isoformat(), str(self.order.order_id)),
            )
        with patch("services.saga_recovery.reserve_for_saga", new_callable=AsyncMock) as reserve:
            result = await recover_interrupted_reservations()
        self.assertEqual(result["pending_found"], 0)
        reserve.assert_not_awaited()

    async def test_busy_lease_prevents_recovery(self):
        from services.saga_leases import acquire_saga_lease, release_saga_lease
        token = acquire_saga_lease(self.order.order_id)
        self.assertIsNotNone(token)
        try:
            with patch("services.saga_recovery.reserve_for_saga", new_callable=AsyncMock) as reserve:
                result = await recover_interrupted_reservations()
            self.assertEqual(result["skipped"], 1)
            reserve.assert_not_awaited()
        finally:
            release_saga_lease(self.order.order_id, token)

    async def test_uncertain_payment_remains_unconfirmed(self):
        self.change_state(SagaState.RESERVED)
        with patch("services.saga_recovery.process_payment_for_saga", new_callable=AsyncMock,
                   side_effect=PaymentResultUnknown("unknown")) as pay:
            result = await recover_interrupted_reservations()
        self.assertEqual(result["failed"], 1)
        pay.assert_awaited_once()
        self.assertEqual(storage.get_order(self.order.order_id).status, OrderStatus.PENDING)


if __name__ == "__main__":
    unittest.main()
