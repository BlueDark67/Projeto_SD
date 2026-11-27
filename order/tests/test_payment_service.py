
import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

from clients.payment_service import process_payment
from resilience.circuit_breaker import (
    CircuitBreaker,
    CircuitOpenError,
)


class PaymentServiceTests(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.order_id = uuid4()
        self.amount = Decimal("40.00")

        self.breaker = CircuitBreaker(
            failure_threshold=3,
            recovery_timeout=15,
            latency_threshold=5,
        )

        patcher = patch(
            "clients.payment_service.circuit_breaker",
            self.breaker,
        )

        patcher.start()
        self.addCleanup(patcher.stop)

    def payment_response(self, code, status=None):
        data = {"status": status} if status else {}

        return httpx.Response(
            status_code=code,
            json=data,
            request=httpx.Request(
                "POST",
                "http://payment:8004/payments",
            ),
        )

    async def test_successful_payment(self):
        with patch(
            "clients.payment_service.create_payment",
            new_callable=AsyncMock,
        ) as mock_payment:

            mock_payment.return_value = self.payment_response(
                201,
                "SUCCESS",
            )

            response = await process_payment(
                self.order_id,
                self.amount,
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(mock_payment.await_count, 1)

    async def test_retry_after_http_500(self):
        with patch(
            "clients.payment_service.create_payment",
            new_callable=AsyncMock,
        ) as mock_payment:

            mock_payment.side_effect = [
                self.payment_response(500, "FAILED"),
                self.payment_response(201, "SUCCESS"),
            ]

            response = await process_payment(
                self.order_id,
                self.amount,
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(mock_payment.await_count, 2)

    async def test_http_409_is_not_retried(self):
        with patch(
            "clients.payment_service.create_payment",
            new_callable=AsyncMock,
        ) as mock_payment:

            mock_payment.return_value = self.payment_response(
                409
            )

            response = await process_payment(
                self.order_id,
                self.amount,
            )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(mock_payment.await_count, 1)

    async def test_http_422_is_not_retried(self):
        with patch(
            "clients.payment_service.create_payment",
            new_callable=AsyncMock,
        ) as mock_payment:

            mock_payment.return_value = self.payment_response(
                422
            )

            response = await process_payment(
                self.order_id,
                self.amount,
            )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(mock_payment.await_count, 1)

    async def test_circuit_open_blocks_calls(self):
        self.breaker.failure_threshold = 1

        with patch(
            "clients.payment_service.create_payment",
            new_callable=AsyncMock,
        ) as mock_payment:

            mock_payment.return_value = self.payment_response(
                500,
                "FAILED",
            )

            with self.assertRaises(CircuitOpenError):
                await process_payment(
                    self.order_id,
                    self.amount,
                )

            self.assertEqual(mock_payment.await_count, 1)


if __name__ == "__main__":
    unittest.main()
