
import sqlite3
import unittest

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from models.order import OrderResponse, OrderStatus
from services.reconciliation import reconcile_order


class SagaReconciliationTests(
    unittest.IsolatedAsyncioTestCase
):

    def setUp(self):
        self.order = OrderResponse(
            order_id=uuid4(),
            customer_id=uuid4(),
            event_id=1,
            quantity=2,
            email="reconciliation@example.com",
            created_at=datetime.now(timezone.utc),
            total_amount=Decimal("20.00"),
            status=OrderStatus.PENDING,
        )

    async def test_saga_order_skips_legacy_payment(self):
        """
        Uma encomenda com Saga nao pode
        voltar a executar o Payment antigo.
        """

        saga = {
            "order_id": str(self.order.order_id),
            "state": "PAYMENT_UNKNOWN",
        }

        with (
            patch(
                "services.reconciliation.get_saga",
                return_value=saga,
            ) as get_saga_mock,
            patch(
                "services.reconciliation.process_payment",
                new_callable=AsyncMock,
            ) as payment_mock,
        ):
            result = await reconcile_order(self.order)

        self.assertFalse(result)

        get_saga_mock.assert_called_once_with(
            self.order.order_id
        )

        payment_mock.assert_not_awaited()

    async def test_confirmed_order_is_not_reprocessed(self):
        """
        Uma Order CONFIRMED nao pode
        ser submetida novamente a pagamento.
        """

        self.order.status = OrderStatus.CONFIRMED

        with (
            patch(
                "services.reconciliation.get_saga",
            ) as get_saga_mock,
            patch(
                "services.reconciliation.process_payment",
                new_callable=AsyncMock,
            ) as payment_mock,
        ):
            result = await reconcile_order(self.order)

        self.assertFalse(result)

        get_saga_mock.assert_not_called()
        payment_mock.assert_not_awaited()

    async def test_saga_lookup_failure_blocks_payment(self):
        """
        Se a base de dados nao permitir
        verificar a Saga, nao executar Payment.
        """

        with (
            patch(
                "services.reconciliation.get_saga",
                side_effect=sqlite3.OperationalError(
                    "Database unavailable"
                ),
            ),
            patch(
                "services.reconciliation.process_payment",
                new_callable=AsyncMock,
            ) as payment_mock,
        ):
            result = await reconcile_order(self.order)

        self.assertFalse(result)
        payment_mock.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
