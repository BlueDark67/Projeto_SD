
import os

from decimal import Decimal
from uuid import UUID

import httpx
from httpx_aiohttp import HttpxAiohttpClient

from monitoring.metrics import payment_client_requests_total


PAYMENT_URL = os.getenv(
    "PAYMENT_URL",
    "http://payment:8004"
)

PAYMENT_TIMEOUT = float(
    os.getenv("PAYMENT_TIMEOUT", "5.0")
)


# Cliente partilhado: criar um AsyncClient por chamada (contexto SSL incluido)
# consumia a maior parte do CPU do Order a 50 pedidos/s.
_client: httpx.AsyncClient | None = None


def _get_client() -> httpx.AsyncClient:

    global _client

    if _client is None or _client.is_closed:
        _client = HttpxAiohttpClient(
            timeout=PAYMENT_TIMEOUT,
            limits=httpx.Limits(
                max_connections=200,
                max_keepalive_connections=100,
            ),
        )

    return _client


async def close_payment_client() -> None:

    global _client

    client, _client = _client, None

    if client is not None:
        await client.aclose()


async def create_payment(
    order_id: UUID,
    amount: Decimal,
) -> httpx.Response:

    payload = {
        "order_id": str(order_id),
        "amount": f"{amount:.2f}"
    }

    try:
        response = await _get_client().post(
            f"{PAYMENT_URL}/payments",
            json=payload
        )

    except httpx.RequestError as error:
        status = "timeout" if isinstance(error, httpx.TimeoutException) else "network_error"
        payment_client_requests_total.labels(status=status).inc()
        raise

    payment_client_requests_total.labels(
        status=str(response.status_code)
    ).inc()

    return response


async def get_payment_status(
    order_id: UUID,
) -> httpx.Response:
    """
    Consulta o estado de um pagamento sem o processar.

    Nao passa pelo circuit breaker e nao conta em
    payment_client_requests_total: essa metrica
    mede apenas chamadas POST /payments.
    """

    return await _get_client().get(
        f"{PAYMENT_URL}/payments/orders/{order_id}"
    )
