
import sqlite3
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
    abort_saga_without_reservation,
    create_order_with_saga,
    get_saga,
)


class SagaAtomicTests(unittest.TestCase):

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
            email="saga-atomic@example.com",
            created_at=datetime.now(timezone.utc),
            total_amount=Decimal("20.00"),
            status=OrderStatus.PENDING,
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

    def test_create_order_and_saga_atomically(self):
        create_order_with_saga(self.order)

        saved_order = storage.get_order(
            self.order.order_id
        )

        saga = get_saga(
            self.order.order_id
        )

        self.assertIsNotNone(saved_order)
        self.assertIsNotNone(saga)

        self.assertEqual(
            saved_order.status,
            OrderStatus.PENDING,
        )

        self.assertEqual(
            saga["state"],
            SagaState.RESERVE_PENDING.value,
        )

    def test_duplicate_order_rolls_back(self):
        create_order_with_saga(self.order)

        with self.assertRaises(
            sqlite3.IntegrityError
        ):
            create_order_with_saga(self.order)

        self.assertEqual(
            len(storage.get_all_orders()),
            1,
        )

        self.assertEqual(
            get_saga(self.order.order_id)["state"],
            SagaState.RESERVE_PENDING.value,
        )

    def test_abort_updates_order_and_saga(self):
        create_order_with_saga(self.order)

        abort_saga_without_reservation(
            self.order.order_id,
            SagaState.RESERVE_PENDING,
            "Insufficient stock",
        )

        self.assertEqual(
            storage.get_order(
                self.order.order_id
            ).status,
            OrderStatus.FAILED,
        )

        self.assertEqual(
            get_saga(
                self.order.order_id
            )["state"],
            SagaState.ABORTED.value,
        )

        self.assertEqual(
            storage.get_pending_outbox_events(),
            [],
        )

    def test_invalid_abort_preserves_database(self):
        create_order_with_saga(self.order)

        with self.assertRaises(ValueError):
            abort_saga_without_reservation(
                self.order.order_id,
                SagaState.PAYMENT_PENDING,
                "Invalid abort",
            )

        self.assertEqual(
            storage.get_order(
                self.order.order_id
            ).status,
            OrderStatus.PENDING,
        )

        self.assertEqual(
            get_saga(
                self.order.order_id
            )["state"],
            SagaState.RESERVE_PENDING.value,
        )


if __name__ == "__main__":
    unittest.main()
