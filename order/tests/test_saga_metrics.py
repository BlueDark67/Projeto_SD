
import tempfile
import unittest

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from prometheus_client import REGISTRY
import storage

from models.order import OrderResponse, OrderStatus
from monitoring.metrics import (
    saga_compensations_executed_total,
    saga_transactions_aborted_total,
    saga_transactions_initiated_total,
    saga_transactions_success_total,
)
from services.saga_orchestrator import (
    InventoryCompensationPending,
    compensate_saga,
)
from services.saga_storage import (
    SagaState,
    abort_saga_without_reservation,
    complete_saga_with_outbox,
    create_order_with_saga,
    transition_saga,
)


class SagaMetricsTests(unittest.IsolatedAsyncioTestCase):
    def duration_count(self, outcome):
        return REGISTRY.get_sample_value(
            "saga_duration_seconds_count", {"outcome": outcome},
        ) or 0


    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(
            Path(self.temp_dir.name) / "orders.db"
        )

        self.path_patch = patch.object(
            storage, "DATABASE_PATH", self.db_path
        )
        self.path_patch.start()

        self.order = OrderResponse(
            order_id=uuid4(),
            customer_id=uuid4(),
            event_id=1,
            quantity=2,
            email="metrics@example.com",
            created_at=datetime.now(timezone.utc),
            total_amount=Decimal("20.00"),
            status=OrderStatus.PENDING,
        )

    def tearDown(self):
        keeper = storage._keeper_connections.pop(
            self.db_path, None
        )
        if keeper is not None:
            keeper.close()

        storage._initialized_paths.discard(
            self.db_path
        )
        self.path_patch.stop()
        self.temp_dir.cleanup()

    def test_saga_initiated_metric(self):
        before = (
            saga_transactions_initiated_total._value.get()
        )

        create_order_with_saga(self.order)

        after = (
            saga_transactions_initiated_total._value.get()
        )

        self.assertEqual(after - before, 1)

    def test_saga_success_metric(self):
        create_order_with_saga(self.order)

        transition_saga(
            self.order.order_id,
            SagaState.RESERVE_PENDING,
            SagaState.RESERVED,
        )

        transition_saga(
            self.order.order_id,
            SagaState.RESERVED,
            SagaState.PAYMENT_PENDING,
        )

        before = (
            saga_transactions_success_total._value.get()
        )

        durations_before = self.duration_count("success")
        complete_saga_with_outbox(self.order)
        self.assertEqual(self.duration_count("success") - durations_before, 1)

        after = (
            saga_transactions_success_total._value.get()
        )

        self.assertEqual(after - before, 1)
        self.assertEqual(
            self.order.status,
            OrderStatus.CONFIRMED,
        )

    def test_saga_aborted_metric(self):
        create_order_with_saga(self.order)
        durations_before = self.duration_count("compensated")

        before = (
            saga_transactions_aborted_total._value.get()
        )

        abort_saga_without_reservation(
            self.order.order_id,
            SagaState.RESERVE_PENDING,
            "Insufficient stock",
        )

        after = (
            saga_transactions_aborted_total._value.get()
        )

        self.assertEqual(after - before, 1)
        self.assertEqual(self.duration_count("compensated"), durations_before)

    async def test_compensation_failure_then_success(self):
        create_order_with_saga(self.order)
        durations_before = self.duration_count("compensated")

        transition_saga(
            self.order.order_id,
            SagaState.RESERVE_PENDING,
            SagaState.RESERVED,
        )

        transition_saga(
            self.order.order_id,
            SagaState.RESERVED,
            SagaState.COMPENSATION_PENDING,
        )

        failed_counter = (
            saga_compensations_executed_total.labels(
                outcome="failed"
            )
        )

        success_counter = (
            saga_compensations_executed_total.labels(
                outcome="success"
            )
        )

        failed_before = failed_counter._value.get()
        success_before = success_counter._value.get()

        timeout = httpx.ReadTimeout(
            "Inventory timeout",
            request=httpx.Request(
                "POST",
                "http://inventory:8005/inventory/release",
            ),
        )

        successful_release = httpx.Response(
            200,
            json={
                "order_id": str(self.order.order_id),
                "status": "RELEASED",
            },
            request=httpx.Request(
                "POST",
                "http://inventory:8005/inventory/release",
            ),
        )

        with patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            side_effect=[timeout, successful_release],
        ) as release:

            with self.assertRaises(
                InventoryCompensationPending
            ):
                await compensate_saga(self.order)

            self.assertEqual(self.duration_count("compensated"), durations_before)
            await compensate_saga(self.order)

        self.assertEqual(self.duration_count("compensated") - durations_before, 1)
        self.assertEqual(release.await_count, 2)

        self.assertEqual(
            failed_counter._value.get() - failed_before,
            1,
        )

        self.assertEqual(
            success_counter._value.get() - success_before,
            1,
        )

        self.assertEqual(
            storage.get_order(self.order.order_id).status,
            OrderStatus.FAILED,
        )


if __name__ == "__main__":
    unittest.main()
