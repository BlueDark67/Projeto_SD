
import tempfile
import unittest

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import storage

from models.order import OrderResponse, OrderStatus
from services.saga_recovery import (
    recover_pending_compensations,
)
from services.saga_storage import (
    SagaState,
    create_saga,
    get_pending_compensations,
    get_saga,
    transition_saga,
)


class SagaRecoveryTests(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()

        self.db_path = str(
            Path(self.temp_dir.name) / "orders.db"
        )

        self.path_patch = patch.object(
            storage,
            "DATABASE_PATH",
            self.db_path,
        )
        self.path_patch.start()

        self.order = OrderResponse(
            order_id=uuid4(),
            customer_id=uuid4(),
            event_id=1,
            quantity=2,
            email="saga-recovery@example.com",
            created_at=datetime.now(timezone.utc),
            total_amount=Decimal("20.00"),
            status=OrderStatus.PENDING,
        )

        storage.save_order(self.order)
        create_saga(self.order.order_id)

    def tearDown(self):
        keeper = storage._keeper_connections.pop(
            self.db_path,
            None,
        )

        if keeper is not None:
            keeper.close()

        storage._initialized_paths.discard(
            self.db_path
        )

        self.path_patch.stop()
        self.temp_dir.cleanup()

    def prepare_compensation(self):
        transition_saga(
            self.order.order_id,
            SagaState.RESERVE_PENDING,
            SagaState.RESERVED,
        )

        transition_saga(
            self.order.order_id,
            SagaState.RESERVED,
            SagaState.COMPENSATION_PENDING,
            "Payment rejected",
        )

    def inventory_response(self, code, body):
        return httpx.Response(
            status_code=code,
            json=body,
            request=httpx.Request(
                "POST",
                "http://inventory:8005/inventory/release",
            ),
        )

    def saga_state(self):
        return get_saga(
            self.order.order_id
        )["state"]

    def order_status(self):
        return storage.get_order(
            self.order.order_id
        ).status

    async def test_no_pending_compensations(self):
        with patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
        ) as release:

            result = await recover_pending_compensations()

        release.assert_not_awaited()

        self.assertEqual(
            result,
            {
                "pending_found": 0,
                "recovered": 0,
                "failed": 0,
            },
        )

    async def test_recover_successful_compensation(self):
        self.prepare_compensation()

        released = self.inventory_response(
            200,
            {
                "order_id": str(self.order.order_id),
                "status": "RELEASED",
            },
        )

        with patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            return_value=released,
        ) as release:

            result = await recover_pending_compensations()

        release.assert_awaited_once_with(
            self.order.order_id
        )

        self.assertEqual(result["pending_found"], 1)
        self.assertEqual(result["recovered"], 1)
        self.assertEqual(result["failed"], 0)

        self.assertEqual(
            self.saga_state(),
            SagaState.ABORTED.value,
        )

        self.assertEqual(
            self.order_status(),
            OrderStatus.FAILED,
        )

        self.assertEqual(
            get_pending_compensations(),
            [],
        )

    async def test_timeout_keeps_compensation_pending(self):
        self.prepare_compensation()

        timeout = httpx.ReadTimeout(
            "Inventory timeout",
            request=httpx.Request(
                "POST",
                "http://inventory:8005/inventory/release",
            ),
        )

        with patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            side_effect=timeout,
        ):
            result = await recover_pending_compensations()

        self.assertEqual(result["pending_found"], 1)
        self.assertEqual(result["recovered"], 0)
        self.assertEqual(result["failed"], 1)

        self.assertEqual(
            self.saga_state(),
            SagaState.COMPENSATION_PENDING.value,
        )

        self.assertEqual(
            self.order_status(),
            OrderStatus.PENDING,
        )

    async def test_http_503_keeps_compensation_pending(self):
        self.prepare_compensation()

        unavailable = self.inventory_response(
            503,
            {
                "detail": {
                    "code": "INVENTORY_UNAVAILABLE",
                }
            },
        )

        with patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            return_value=unavailable,
        ):
            result = await recover_pending_compensations()

        self.assertEqual(result["recovered"], 0)
        self.assertEqual(result["failed"], 1)

        self.assertEqual(
            self.saga_state(),
            SagaState.COMPENSATION_PENDING.value,
        )

    async def test_recovery_after_temporary_failure(self):
        self.prepare_compensation()

        timeout = httpx.ReadTimeout(
            "Inventory timeout",
            request=httpx.Request(
                "POST",
                "http://inventory:8005/inventory/release",
            ),
        )

        released = self.inventory_response(
            200,
            {
                "order_id": str(self.order.order_id),
                "status": "RELEASED",
            },
        )

        with patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            side_effect=[timeout, released],
        ) as release:

            first = await recover_pending_compensations()
            second = await recover_pending_compensations()

        self.assertEqual(first["failed"], 1)
        self.assertEqual(second["recovered"], 1)

        self.assertEqual(release.await_count, 2)

        self.assertEqual(
            self.saga_state(),
            SagaState.ABORTED.value,
        )

        self.assertEqual(
            self.order_status(),
            OrderStatus.FAILED,
        )

    async def test_completed_recovery_is_not_repeated(self):
        self.prepare_compensation()

        released = self.inventory_response(
            200,
            {
                "order_id": str(self.order.order_id),
                "status": "RELEASED",
            },
        )

        with patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            return_value=released,
        ) as release:

            first = await recover_pending_compensations()
            second = await recover_pending_compensations()

        self.assertEqual(first["recovered"], 1)
        self.assertEqual(second["pending_found"], 0)

        release.assert_awaited_once()

    async def test_recovery_does_not_publish_order_created(self):
        self.prepare_compensation()

        released = self.inventory_response(
            200,
            {
                "order_id": str(self.order.order_id),
                "status": "RELEASED",
            },
        )

        with patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            return_value=released,
        ):
            await recover_pending_compensations()

        self.assertEqual(
            storage.get_pending_outbox_events(),
            [],
        )


if __name__ == "__main__":
    unittest.main()
