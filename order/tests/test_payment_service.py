
import unittest

from decimal import Decimal
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

from clients.payment_service import (
    PaymentFailedError,
    TemporaryPaymentError,
    process_payment,
)

from resilience.circuit_breaker import (
    CircuitBreaker,
    CircuitOpenError,
    CircuitState,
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

        self.assertEqual(
            response.status_code,
            201,
        )

        self.assertEqual(
            mock_payment.await_count,
            1,
        )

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

        self.assertEqual(
            response.status_code,
            201,
        )

        self.assertEqual(
            mock_payment.await_count,
            2,
        )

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

        self.assertEqual(
            response.status_code,
            409,
        )

        self.assertEqual(
            mock_payment.await_count,
            1,
        )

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

        self.assertEqual(
            response.status_code,
            422,
        )

        self.assertEqual(
            mock_payment.await_count,
            1,
        )

    async def test_recorded_failure_raises_payment_failed_error(self):
        with patch(
            "clients.payment_service.create_payment",
            new_callable=AsyncMock,
            return_value=self.payment_response(500, "FAILED"),
        ), patch(
            "clients.payment_service.PAYMENT_MAX_ATTEMPTS",
            1,
        ):
            with self.assertRaises(PaymentFailedError):
                await process_payment(
                    self.order_id,
                    self.amount,
                )

    async def test_storage_error_is_not_a_recorded_failure(self):
        storage_error = httpx.Response(
            status_code=500,
            json={"detail": "Payment storage unavailable"},
            request=httpx.Request(
                "POST",
                "http://payment:8004/payments",
            ),
        )

        with patch(
            "clients.payment_service.create_payment",
            new_callable=AsyncMock,
            return_value=storage_error,
        ):
            with self.assertRaises(
                TemporaryPaymentError
            ) as caught:
                await process_payment(
                    self.order_id,
                    self.amount,
                )

        self.assertNotIsInstance(
            caught.exception,
            PaymentFailedError,
        )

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

            # Primeira chamada:
            # O Payment devolve HTTP 500.
            # O Circuit Breaker abre, mas o Retry
            # preserva a excecao original.
            with self.assertRaises(
                TemporaryPaymentError
            ):
                await process_payment(
                    self.order_id,
                    self.amount,
                )

            # Confirmar que o circuito abriu.
            self.assertEqual(
                self.breaker.state,
                CircuitState.OPEN,
            )

            # O Payment foi contactado uma vez.
            self.assertEqual(
                mock_payment.await_count,
                1,
            )

            # Segunda chamada:
            # O circuito ja esta OPEN.
            # O pedido e bloqueado antes de
            # chegar ao Payment.
            with self.assertRaises(
                CircuitOpenError
            ):
                await process_payment(
                    self.order_id,
                    self.amount,
                )

            # Nao existem chamadas adicionais
            # ao servico Payment.
            self.assertEqual(
                mock_payment.await_count,
                1,
            )


if __name__ == "__main__":
    unittest.main()
