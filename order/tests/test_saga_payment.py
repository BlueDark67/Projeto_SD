
import tempfile
import unittest

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import storage

from clients.payment_service import (
    PaymentFailedError,
    TemporaryPaymentError,
)
from models.order import OrderResponse, OrderStatus
from resilience.circuit_breaker import CircuitOpenError
from services.saga_orchestrator import (
    InventoryCompensationPending,
    PaymentRejected,
    PaymentResultUnknown,
    PaymentUnavailable,
    process_payment_for_saga,
)
from services.saga_storage import (
    SagaState,
    create_saga,
    get_saga,
    transition_saga,
)


class SagaPaymentTests(unittest.IsolatedAsyncioTestCase):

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
            email="saga-payment@example.com",
            created_at=datetime.now(timezone.utc),
            total_amount=Decimal("20.00"),
            status=OrderStatus.PENDING,
        )

        self.cancel = self.enterContext(patch(
            "services.saga_orchestrator.cancel_payment",
            return_value=httpx.Response(200, json={
                "order_id": str(self.order.order_id), "status": "CANCELLED",
            }),
        ))
        storage.save_order(self.order)
        create_saga(self.order.order_id)

        transition_saga(
            self.order.order_id,
            SagaState.RESERVE_PENDING,
            SagaState.RESERVED,
        )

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

    def payment_response(self, status_code, body):
        return httpx.Response(
            status_code,
            json=body,
            request=httpx.Request(
                "POST",
                "http://payment:8003/payments",
            ),
        )

    def inventory_response(self, status_code, body):
        return httpx.Response(
            status_code,
            json=body,
            request=httpx.Request(
                "POST",
                "http://inventory:8005/inventory/release",
            ),
        )

    def saga_state(self):
        return get_saga(self.order.order_id)["state"]

    def order_status(self):
        return storage.get_order(
            self.order.order_id
        ).status

    async def test_payment_success(self):
        response = self.payment_response(
            201,
            {"status": "SUCCESS"},
        )

        with patch(
            "services.saga_orchestrator.process_payment",
            new_callable=AsyncMock,
            return_value=response,
        ) as payment:
            await process_payment_for_saga(self.order)

        payment.assert_awaited_once_with(
            self.order.order_id,
            self.order.total_amount,
        )

        self.assertEqual(
            self.saga_state(),
            SagaState.COMPLETED.value,
        )
        self.assertEqual(
            self.order_status(),
            OrderStatus.CONFIRMED,
        )

        events = storage.get_pending_outbox_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(
            events[0]["order_id"],
            str(self.order.order_id),
        )

    async def test_payment_timeout(self):
        timeout = httpx.ReadTimeout(
            "Payment timeout",
            request=httpx.Request(
                "POST",
                "http://payment:8003/payments",
            ),
        )

        with patch(
            "services.saga_orchestrator.process_payment",
            new_callable=AsyncMock,
            side_effect=timeout,
        ):
            with self.assertRaises(PaymentResultUnknown):
                await process_payment_for_saga(self.order)

        self.assertEqual(
            self.saga_state(),
            SagaState.PAYMENT_UNKNOWN.value,
        )
        self.assertEqual(
            self.order_status(),
            OrderStatus.PENDING,
        )
        self.assertEqual(
            storage.get_pending_outbox_events(),
            [],
        )

    def released_response(self):
        return self.inventory_response(
            200,
            {
                "order_id": str(self.order.order_id),
                "status": "RELEASED",
            },
        )

    async def test_circuit_open_releases_and_fails_order(self):
        with patch(
            "services.saga_orchestrator.process_payment",
            new_callable=AsyncMock,
            side_effect=CircuitOpenError(
                "Payment unavailable"
            ),
        ), patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            return_value=self.released_response(),
        ) as release:
            with self.assertRaises(PaymentUnavailable):
                await process_payment_for_saga(self.order)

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
        self.assertEqual(
            storage.get_pending_outbox_events(),
            [],
        )

    async def test_circuit_open_with_release_failure_stays_pending(self):
        unavailable = self.inventory_response(
            503,
            {"detail": "Inventory unavailable"},
        )

        with patch(
            "services.saga_orchestrator.process_payment",
            new_callable=AsyncMock,
            side_effect=CircuitOpenError(
                "Payment unavailable"
            ),
        ), patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            return_value=unavailable,
        ):
            with self.assertRaises(PaymentUnavailable):
                await process_payment_for_saga(self.order)

        # O worker de recuperacao repete o release.
        self.assertEqual(
            self.saga_state(),
            SagaState.COMPENSATION_PENDING.value,
        )
        self.assertEqual(
            self.order_status(),
            OrderStatus.PENDING,
        )

    async def test_unconfirmed_cancel_keeps_reservation(self):
        self.cancel.side_effect = httpx.ReadTimeout("cancel timeout")
        with patch("services.saga_orchestrator.process_payment", side_effect=PaymentFailedError()), \
             patch("services.saga_orchestrator.release_inventory") as release:
            with self.assertRaises(PaymentResultUnknown):
                await process_payment_for_saga(self.order)
        release.assert_not_awaited()
        self.assertEqual(self.saga_state(), SagaState.PAYMENT_UNKNOWN.value)
        self.assertEqual(self.order_status(), OrderStatus.PENDING)

    async def test_success_wins_over_rejection_during_cancellation(self):
        key = str(self.order.order_id)
        self.cancel.return_value = self.payment_response(200, {
            "order_id": key, "status": "SUCCESS",
            "payment": {"order_id": key, "amount": "20.00", "status": "SUCCESS"},
        })
        with patch("services.saga_orchestrator.process_payment", side_effect=PaymentFailedError()), \
             patch("services.saga_orchestrator.release_inventory") as release:
            await process_payment_for_saga(self.order)
        release.assert_not_awaited()
        self.assertEqual(self.order_status(), OrderStatus.CONFIRMED)
        self.assertEqual(len(storage.get_pending_outbox_events()), 1)

    async def test_recorded_payment_failure_compensates(self):
        with patch(
            "services.saga_orchestrator.process_payment",
            new_callable=AsyncMock,
            side_effect=PaymentFailedError("FAILED"),
        ), patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            return_value=self.released_response(),
        ) as release:
            with self.assertRaises(PaymentRejected):
                await process_payment_for_saga(self.order)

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

    async def test_unrecorded_payment_error_stays_unknown(self):
        # Ultima tentativa sem resposta fiavel (ou erro de
        # armazenamento do Payment): pode ter havido cobranca.
        with patch(
            "services.saga_orchestrator.process_payment",
            new_callable=AsyncMock,
            side_effect=TemporaryPaymentError(
                "Payment storage unavailable"
            ),
        ), patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
        ) as release:
            with self.assertRaises(PaymentResultUnknown):
                await process_payment_for_saga(self.order)

        release.assert_not_awaited()
        self.assertEqual(
            self.saga_state(),
            SagaState.PAYMENT_UNKNOWN.value,
        )
        self.assertEqual(
            self.order_status(),
            OrderStatus.PENDING,
        )

    async def test_payment_http_409(self):
        response = self.payment_response(
            409,
            {"detail": "Payment conflict"},
        )

        with patch(
            "services.saga_orchestrator.process_payment",
            new_callable=AsyncMock,
            return_value=response,
        ):
            with self.assertRaises(PaymentResultUnknown):
                await process_payment_for_saga(self.order)

        self.assertEqual(
            self.saga_state(),
            SagaState.PAYMENT_UNKNOWN.value,
        )

    async def test_payment_rejected_compensates(self):
        rejected = self.payment_response(
            422,
            {"detail": "Payment rejected"},
        )

        released = self.inventory_response(
            200,
            {
                "order_id": str(self.order.order_id),
                "status": "RELEASED",
            },
        )

        with patch(
            "services.saga_orchestrator.process_payment",
            new_callable=AsyncMock,
            return_value=rejected,
        ) as payment, patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            return_value=released,
        ) as release:

            with self.assertRaises(PaymentRejected):
                await process_payment_for_saga(self.order)

        payment.assert_awaited_once()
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
        self.assertEqual(
            storage.get_pending_outbox_events(),
            [],
        )

    async def test_compensation_failure_is_persisted(self):
        rejected = self.payment_response(
            422,
            {"detail": "Payment rejected"},
        )

        unavailable = self.inventory_response(
            503,
            {"detail": "Inventory unavailable"},
        )

        with patch(
            "services.saga_orchestrator.process_payment",
            new_callable=AsyncMock,
            return_value=rejected,
        ), patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            return_value=unavailable,
        ):

            with self.assertRaises(
                InventoryCompensationPending
            ):
                await process_payment_for_saga(self.order)

        self.assertEqual(
            self.saga_state(),
            SagaState.COMPENSATION_PENDING.value,
        )
        self.assertEqual(
            self.order_status(),
            OrderStatus.PENDING,
        )
        self.assertEqual(
            storage.get_pending_outbox_events(),
            [],
        )

    async def test_payment_requires_reservation(self):
        transition_saga(
            self.order.order_id,
            SagaState.RESERVED,
            SagaState.COMPENSATION_PENDING,
        )

        with patch(
            "services.saga_orchestrator.process_payment",
            new_callable=AsyncMock,
        ) as payment:

            with self.assertRaises(ValueError):
                await process_payment_for_saga(self.order)

        payment.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
