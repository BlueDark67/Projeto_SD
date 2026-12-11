
import tempfile
import unittest

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import storage

from models.order import OrderResponse, OrderStatus

from services.saga_storage import (
    SagaState,
    complete_saga_with_outbox,
    create_saga,
    get_pending_compensations,
    get_recoverable_sagas,
    get_saga,
    transition_saga,
)


class SagaStorageTests(unittest.TestCase):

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
            email="saga-test@example.com",
            created_at=datetime.now(timezone.utc),
            total_amount=Decimal("20.00"),
            status=OrderStatus.PENDING,
        )

        storage.save_order(self.order)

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

    def test_create_saga(self):
        saga = create_saga(self.order.order_id)

        self.assertEqual(
            saga["state"],
            SagaState.RESERVE_PENDING.value,
        )

        self.assertEqual(
            saga["order_id"],
            str(self.order.order_id),
        )

    def test_create_saga_is_idempotent(self):
        first = create_saga(self.order.order_id)
        second = create_saga(self.order.order_id)

        self.assertEqual(first, second)

    def test_saga_state_transitions(self):
        create_saga(self.order.order_id)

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

        saga = get_saga(self.order.order_id)

        self.assertEqual(
            saga["state"],
            SagaState.PAYMENT_PENDING.value,
        )

    def test_compensation_survives_reload(self):
        create_saga(self.order.order_id)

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

        pending = get_pending_compensations()

        self.assertEqual(len(pending), 1)

        self.assertEqual(
            pending[0]["order_id"],
            str(self.order.order_id),
        )

        self.assertEqual(
            get_saga(self.order.order_id)["state"],
            SagaState.COMPENSATION_PENDING.value,
        )

    def test_finished_saga_is_not_recoverable(self):
        create_saga(self.order.order_id)

        transition_saga(
            self.order.order_id,
            SagaState.RESERVE_PENDING,
            SagaState.ABORTED,
            "Insufficient stock",
        )

        self.assertEqual(
            get_recoverable_sagas(),
            [],
        )

    def test_reject_invalid_transition(self):
        create_saga(self.order.order_id)

        with self.assertRaises(ValueError):
            transition_saga(
                self.order.order_id,
                SagaState.RESERVE_PENDING,
                SagaState.COMPLETED,
            )

    def test_reject_stale_transition(self):
        create_saga(self.order.order_id)

        transition_saga(
            self.order.order_id,
            SagaState.RESERVE_PENDING,
            SagaState.RESERVED,
        )

        with self.assertRaises(ValueError):
            transition_saga(
                self.order.order_id,
                SagaState.RESERVE_PENDING,
                SagaState.ABORTED,
            )

    def test_unknown_order_cannot_start_saga(self):
        with self.assertRaises(ValueError):
            create_saga(uuid4())

    def test_complete_saga_with_outbox_is_atomic(self):
        create_saga(self.order.order_id)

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

        complete_saga_with_outbox(self.order)

        saved_order = storage.get_order(
            self.order.order_id
        )

        saved_saga = get_saga(
            self.order.order_id
        )

        pending_events = (
            storage.get_pending_outbox_events()
        )

        self.assertEqual(
            saved_order.status,
            OrderStatus.CONFIRMED,
        )

        self.assertEqual(
            saved_saga["state"],
            SagaState.COMPLETED.value,
        )

        self.assertEqual(
            len(pending_events),
            1,
        )

        self.assertEqual(
            pending_events[0]["order_id"],
            str(self.order.order_id),
        )

    def test_cannot_complete_saga_before_payment(self):
        create_saga(self.order.order_id)

        with self.assertRaises(ValueError):
            complete_saga_with_outbox(
                self.order
            )

        saved_order = storage.get_order(
            self.order.order_id
        )

        self.assertEqual(
            saved_order.status,
            OrderStatus.PENDING,
        )

        self.assertEqual(
            storage.get_pending_outbox_events(),
            [],
        )


if __name__ == "__main__":
    unittest.main()
