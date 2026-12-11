
import os
from decimal import Decimal
from uuid import UUID

import httpx

from clients.payment_client import create_payment
from resilience.circuit_breaker import (
    CircuitOpenError,
    circuit_breaker,
)
from resilience.retry import retry_with_jitter


PAYMENT_MAX_ATTEMPTS = int(
    os.getenv("PAYMENT_MAX_ATTEMPTS", "3")
)

PAYMENT_RETRY_BASE_DELAY = float(
    os.getenv("PAYMENT_RETRY_BASE_DELAY", "0.2")
)

PAYMENT_RETRY_MAX_DELAY = float(
    os.getenv("PAYMENT_RETRY_MAX_DELAY", "2.0")
)


class TemporaryPaymentError(Exception):
    """Erro recuperável do Payment Service."""


class PaymentFailedError(TemporaryPaymentError):
    """
    O Payment gravou a tentativa como FAILED (HTTP 500 com
    status FAILED). Continua a ser repetivel, mas depois da
    ultima tentativa o resultado e conhecido: nao houve cobranca.
    """


def _is_recorded_failure(response: httpx.Response) -> bool:
    try:
        body = response.json()
    except ValueError:
        return False

    return (
        isinstance(body, dict)
        and body.get("status") == "FAILED"
    )


def should_retry_payment(error: Exception) -> bool:
    return isinstance(
        error,
        (
            httpx.RequestError,
            TemporaryPaymentError,
            TimeoutError,
        ),
    )


async def process_payment(
    order_id: UUID,
    amount: Decimal,
) -> httpx.Response:

    async def payment_operation() -> httpx.Response:

        response = await create_payment(
            order_id=order_id,
            amount=amount,
        )

        if response.status_code in (200, 201):
            if response.json().get("status") != "SUCCESS":
                raise TemporaryPaymentError(
                    "Unexpected Payment success response"
                )

            return response

        if response.status_code in (409, 422):
            return response

        if response.status_code >= 500:
            if _is_recorded_failure(response):
                raise PaymentFailedError(
                    f"Payment returned HTTP {response.status_code} FAILED"
                )

            raise TemporaryPaymentError(
                f"Payment returned HTTP {response.status_code}"
            )

        return response

    return await retry_with_jitter(
        operation=payment_operation,
        breaker=circuit_breaker,
        should_retry=should_retry_payment,
        max_attempts=PAYMENT_MAX_ATTEMPTS,
        base_delay=PAYMENT_RETRY_BASE_DELAY,
        max_delay=PAYMENT_RETRY_MAX_DELAY,
    )
