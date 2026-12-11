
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

from services.saga_orchestrator import (
    InventoryCompensationPending,
    InventoryConflictError,
    InventoryReservationUnknown,
    InventoryStockError,
    compensate_saga,
    reserve_for_saga,
)

from services.saga_storage import (
    SagaState,
    create_saga,
    get_saga,
    transition_saga,
)


class SagaOrchestratorTests(
    unittest.IsolatedAsyncioTestCase
):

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
            email="saga-orchestrator@example.com",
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

    def response(self, status_code, body):
        return httpx.Response(
            status_code,
            json=body,
            request=httpx.Request(
                "POST",
                "http://inventory:8005/inventory/reserve",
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

    # --------------------------------------
    # TESTES DA RESERVA
    # --------------------------------------

    async def test_reservation_success(self):
        response = self.response(
            200,
            {
                "order_id": str(self.order.order_id),
                "event_id": 1,
                "quantity": 2,
                "status": "RESERVED",
            },
        )

        with patch(
            "services.saga_orchestrator.reserve_inventory",
            new_callable=AsyncMock,
            return_value=response,
        ) as reserve:
            await reserve_for_saga(self.order)

        reserve.assert_awaited_once_with(
            order_id=self.order.order_id,
            event_id=1,
            quantity=2,
        )

        self.assertEqual(
            self.saga_state(),
            SagaState.RESERVED.value,
        )

        self.assertEqual(
            self.order_status(),
            OrderStatus.PENDING,
        )

    async def test_reservation_is_not_repeated(self):
        response = self.response(
            200,
            {
                "order_id": str(self.order.order_id),
                "event_id": 1,
                "quantity": 2,
                "status": "RESERVED",
            },
        )

        with patch(
            "services.saga_orchestrator.reserve_inventory",
            new_callable=AsyncMock,
            return_value=response,
        ) as reserve:
            await reserve_for_saga(self.order)
            await reserve_for_saga(self.order)

        reserve.assert_awaited_once()

    async def test_insufficient_stock(self):
        response = self.response(
            409,
            {
                "detail": {
                    "code": "INSUFFICIENT_STOCK",
                    "message": "Not enough tickets available",
                }
            },
        )

        with patch(
            "services.saga_orchestrator.reserve_inventory",
            new_callable=AsyncMock,
            return_value=response,
        ):
            with self.assertRaises(
                InventoryStockError
            ):
                await reserve_for_saga(self.order)

        self.assertEqual(
            self.saga_state(),
            SagaState.ABORTED.value,
        )

        # A Order agora e finalizada
        # atomicamente com a Saga.
        self.assertEqual(
            self.order_status(),
            OrderStatus.FAILED,
        )

        self.assertEqual(
            storage.get_pending_outbox_events(),
            [],
        )

    async def test_unknown_event(self):
        response = self.response(
            404,
            {
                "detail": {
                    "code": "EVENT_NOT_FOUND",
                    "message": "Event not found",
                }
            },
        )

        with patch(
            "services.saga_orchestrator.reserve_inventory",
            new_callable=AsyncMock,
            return_value=response,
        ):
            with self.assertRaises(
                InventoryConflictError
            ):
                await reserve_for_saga(self.order)

        self.assertEqual(
            self.saga_state(),
            SagaState.ABORTED.value,
        )

        self.assertEqual(
            self.order_status(),
            OrderStatus.FAILED,
        )

    async def test_inventory_unavailable(self):
        response = self.response(
            503,
            {
                "detail": {
                    "code": "INVENTORY_UNAVAILABLE",
                    "message": "Inventory unavailable",
                }
            },
        )

        with patch(
            "services.saga_orchestrator.reserve_inventory",
            new_callable=AsyncMock,
            return_value=response,
        ):
            with self.assertRaises(
                InventoryReservationUnknown
            ):
                await reserve_for_saga(self.order)

        self.assertEqual(
            self.saga_state(),
            SagaState.RESERVATION_UNKNOWN.value,
        )

        self.assertEqual(
            self.order_status(),
            OrderStatus.PENDING,
        )

    async def test_inventory_timeout(self):
        error = httpx.ReadTimeout(
            "Inventory timeout",
            request=httpx.Request(
                "POST",
                "http://inventory:8005/inventory/reserve",
            ),
        )

        with patch(
            "services.saga_orchestrator.reserve_inventory",
            new_callable=AsyncMock,
            side_effect=error,
        ):
            with self.assertRaises(
                InventoryReservationUnknown
            ):
                await reserve_for_saga(self.order)

        self.assertEqual(
            self.saga_state(),
            SagaState.RESERVATION_UNKNOWN.value,
        )

        self.assertEqual(
            self.order_status(),
            OrderStatus.PENDING,
        )

    async def test_retry_after_timeout(self):
        success = self.response(
            200,
            {
                "order_id": str(self.order.order_id),
                "event_id": 1,
                "quantity": 2,
                "status": "RESERVED",
            },
        )

        timeout = httpx.ReadTimeout(
            "Inventory timeout",
            request=httpx.Request(
                "POST",
                "http://inventory:8005/inventory/reserve",
            ),
        )

        with patch(
            "services.saga_orchestrator.reserve_inventory",
            new_callable=AsyncMock,
            side_effect=[timeout, success],
        ) as reserve:

            with self.assertRaises(
                InventoryReservationUnknown
            ):
                await reserve_for_saga(self.order)

            await reserve_for_saga(self.order)

        self.assertEqual(
            reserve.await_count,
            2,
        )

        self.assertEqual(
            self.saga_state(),
            SagaState.RESERVED.value,
        )

    async def test_reject_invalid_success_response(self):
        response = self.response(
            200,
            {
                "order_id": str(uuid4()),
                "event_id": 1,
                "quantity": 2,
                "status": "RESERVED",
            },
        )

        with patch(
            "services.saga_orchestrator.reserve_inventory",
            new_callable=AsyncMock,
            return_value=response,
        ):
            with self.assertRaises(
                InventoryReservationUnknown
            ):
                await reserve_for_saga(self.order)

        self.assertEqual(
            self.saga_state(),
            SagaState.RESERVATION_UNKNOWN.value,
        )

    # --------------------------------------
    # TESTES DA COMPENSACAO
    # --------------------------------------

    async def test_compensation_success(self):
        self.prepare_compensation()

        response = self.response(
            200,
            {
                "order_id": str(self.order.order_id),
                "status": "RELEASED",
            },
        )

        with patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            return_value=response,
        ) as release:

            await compensate_saga(self.order)

        release.assert_awaited_once_with(
            self.order.order_id
        )

        self.assertEqual(
            self.saga_state(),
            SagaState.ABORTED.value,
        )

        self.assertEqual(
            self.order_status(),
            OrderStatus.FAILED,
        )

    async def test_compensation_is_not_repeated(self):
        self.prepare_compensation()

        response = self.response(
            200,
            {
                "order_id": str(self.order.order_id),
                "status": "RELEASED",
            },
        )

        with patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            return_value=response,
        ) as release:

            await compensate_saga(self.order)
            await compensate_saga(self.order)

        release.assert_awaited_once()

    async def test_compensation_timeout(self):
        self.prepare_compensation()

        error = httpx.ReadTimeout(
            "Inventory timeout",
            request=httpx.Request(
                "POST",
                "http://inventory:8005/inventory/release",
            ),
        )

        with patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            side_effect=error,
        ):
            with self.assertRaises(
                InventoryCompensationPending
            ):
                await compensate_saga(self.order)

        self.assertEqual(
            self.saga_state(),
            SagaState.COMPENSATION_PENDING.value,
        )

        self.assertEqual(
            self.order_status(),
            OrderStatus.PENDING,
        )

    async def test_compensation_http_503(self):
        self.prepare_compensation()

        response = self.response(
            503,
            {
                "detail": {
                    "code": "INVENTORY_UNAVAILABLE",
                    "message": "Inventory unavailable",
                }
            },
        )

        with patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            return_value=response,
        ):
            with self.assertRaises(
                InventoryCompensationPending
            ):
                await compensate_saga(self.order)

        self.assertEqual(
            self.saga_state(),
            SagaState.COMPENSATION_PENDING.value,
        )

        self.assertEqual(
            self.order_status(),
            OrderStatus.PENDING,
        )

    async def test_compensation_retry_after_timeout(self):
        self.prepare_compensation()

        timeout = httpx.ReadTimeout(
            "Inventory timeout",
            request=httpx.Request(
                "POST",
                "http://inventory:8005/inventory/release",
            ),
        )

        success = self.response(
            200,
            {
                "order_id": str(self.order.order_id),
                "status": "RELEASED",
            },
        )

        with patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            side_effect=[timeout, success],
        ) as release:

            with self.assertRaises(
                InventoryCompensationPending
            ):
                await compensate_saga(self.order)

            await compensate_saga(self.order)

        self.assertEqual(
            release.await_count,
            2,
        )

        self.assertEqual(
            self.saga_state(),
            SagaState.ABORTED.value,
        )

        self.assertEqual(
            self.order_status(),
            OrderStatus.FAILED,
        )

    async def test_invalid_compensation_response(self):
        self.prepare_compensation()

        response = self.response(
            200,
            {
                "order_id": str(uuid4()),
                "status": "RELEASED",
            },
        )

        with patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            return_value=response,
        ):
            with self.assertRaises(
                InventoryCompensationPending
            ):
                await compensate_saga(self.order)

        self.assertEqual(
            self.saga_state(),
            SagaState.COMPENSATION_PENDING.value,
        )

        self.assertEqual(
            self.order_status(),
            OrderStatus.PENDING,
        )

    async def test_cannot_compensate_without_pending_state(self):
        with patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
        ) as release:

            with self.assertRaises(ValueError):
                await compensate_saga(self.order)

        release.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
