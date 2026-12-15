import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import storage
from models.order import OrderResponse, OrderStatus
from services.saga_leases import (
    acquire_saga_lease,
    release_saga_lease,
    renew_saga_lease,
)
from services.saga_storage import create_saga


class SagaLeaseTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "orders.db")
        self.path_patch = patch.object(storage, "DATABASE_PATH", self.db_path)
        self.path_patch.start()
        self.order = OrderResponse(
            order_id=uuid4(),
            customer_id=uuid4(),
            event_id=1,
            quantity=2,
            email="lease-test@example.com",
            created_at=datetime.now(timezone.utc),
            total_amount=Decimal("20.00"),
            status=OrderStatus.PENDING,
        )
        storage.save_order(self.order)
        create_saga(self.order.order_id)

    def tearDown(self):
        keeper = storage._keeper_connections.pop(self.db_path, None)
        if keeper is not None:
            keeper.close()
        storage._initialized_paths.discard(self.db_path)
        self.path_patch.stop()
        self.temp_dir.cleanup()

    def test_acquire_and_release(self):
        token = acquire_saga_lease(self.order.order_id)
        self.assertIsNotNone(token)
        self.assertTrue(release_saga_lease(self.order.order_id, token))

    def test_cannot_acquire_existing_lease(self):
        first = acquire_saga_lease(self.order.order_id)
        second = acquire_saga_lease(self.order.order_id)
        self.assertIsNotNone(first)
        self.assertIsNone(second)

    def test_only_owner_can_renew(self):
        token = acquire_saga_lease(self.order.order_id)
        self.assertFalse(renew_saga_lease(self.order.order_id, "invalid-token"))
        self.assertTrue(renew_saga_lease(self.order.order_id, token))

    def test_only_owner_can_release(self):
        token = acquire_saga_lease(self.order.order_id)
        self.assertFalse(release_saga_lease(self.order.order_id, "invalid-token"))
        self.assertTrue(release_saga_lease(self.order.order_id, token))

    def test_expired_lease_can_be_reacquired(self):
        with patch("services.saga_leases._now_ms", return_value=1000):
            first = acquire_saga_lease(self.order.order_id, ttl_seconds=1)
        with patch("services.saga_leases._now_ms", return_value=2001):
            second = acquire_saga_lease(self.order.order_id, ttl_seconds=1)
            self.assertIsNotNone(second)
            self.assertNotEqual(first, second)
            self.assertFalse(renew_saga_lease(self.order.order_id, first))
            self.assertFalse(release_saga_lease(self.order.order_id, first))
            self.assertTrue(renew_saga_lease(self.order.order_id, second))

    def test_concurrent_acquisition_allows_one_owner(self):
        with ThreadPoolExecutor(max_workers=10) as pool:
            tokens = list(pool.map(
                lambda _: acquire_saga_lease(self.order.order_id), range(10)
            ))
        acquired = [token for token in tokens if token is not None]
        self.assertEqual(len(acquired), 1)

    def test_unknown_saga_cannot_acquire_lease(self):
        self.assertIsNone(acquire_saga_lease(uuid4()))


    def test_owner_token_context_not_leaked(self):
        from services.saga_leases import current_saga_lease_token
        self.assertIsNone(current_saga_lease_token(self.order.order_id))


    def test_unowned_transition_rejected_while_lease_is_held(self):
        from services.saga_storage import SagaState, transition_saga

        token = acquire_saga_lease(self.order.order_id)
        self.assertIsNotNone(token)
        with self.assertRaises(ValueError):
            transition_saga(
                self.order.order_id,
                SagaState.RESERVE_PENDING,
                SagaState.RESERVED,
            )
        self.assertTrue(release_saga_lease(self.order.order_id, token))
        transition_saga(
            self.order.order_id,
            SagaState.RESERVE_PENDING,
            SagaState.RESERVED,
        )

    def test_owner_transition_allowed_inside_async_lease(self):
        import asyncio
        from services.saga_leases import saga_lease, current_saga_lease_token
        from services.saga_storage import SagaState, transition_saga, get_saga

        async def run():
            async with saga_lease(self.order.order_id):
                self.assertIsNotNone(current_saga_lease_token(self.order.order_id))
                transition_saga(
                    self.order.order_id,
                    SagaState.RESERVE_PENDING,
                    SagaState.RESERVED,
                )
            self.assertIsNone(current_saga_lease_token(self.order.order_id))

        asyncio.run(run())
        self.assertEqual(get_saga(self.order.order_id)["state"], "RESERVED")

    def test_expired_lease_cannot_authorize_state_change(self):
        import asyncio
        from services.saga_leases import saga_lease
        from services.saga_storage import SagaState, transition_saga

        async def run():
            async with saga_lease(self.order.order_id):
                with closing(storage._connect()) as connection, connection:
                    connection.execute(
                        "UPDATE saga_leases SET expires_at_ms = 0 WHERE order_id = ?",
                        (str(self.order.order_id),),
                    )
                with self.assertRaises(ValueError):
                    transition_saga(
                        self.order.order_id,
                        SagaState.RESERVE_PENDING,
                        SagaState.RESERVED,
                    )

        asyncio.run(run())

    def test_recovery_does_not_compensate_saga_owned_by_request(self):
        import asyncio
        from unittest.mock import AsyncMock
        from services.saga_leases import saga_lease
        from services.saga_recovery import recover_pending_compensations
        from services.saga_storage import SagaState, transition_saga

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

        async def run():
            with patch(
                "services.saga_orchestrator.release_inventory",
                new_callable=AsyncMock,
            ) as release:
                async with saga_lease(self.order.order_id):
                    result = await recover_pending_compensations()
                release.assert_not_awaited()
            self.assertEqual(result["pending_found"], 1)
            self.assertEqual(result["recovered"], 0)
            self.assertEqual(result["failed"], 0)

        asyncio.run(run())

    def test_invalid_ttl_is_rejected(self):
        with self.assertRaises(ValueError):
            acquire_saga_lease(self.order.order_id, ttl_seconds=0)


if __name__ == "__main__":
    unittest.main()
