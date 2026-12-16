from decimal import Decimal
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import pytest
from prometheus_client import REGISTRY

from clients.payment_client import create_payment


def request_count(status):
    return REGISTRY.get_sample_value(
        "payment_client_requests_total", {"status": status}
    ) or 0


@pytest.mark.asyncio
@pytest.mark.parametrize("error, expected", [
    (httpx.ConnectTimeout, "timeout"),
    (httpx.ReadTimeout, "timeout"),
    (httpx.WriteTimeout, "timeout"),
    (httpx.PoolTimeout, "timeout"),
    (httpx.ConnectError, "network_error"),
])
async def test_payment_error_counted_once(error, expected):
    before = {s: request_count(s) for s in ("timeout", "network_error")}
    with patch("clients.payment_client._get_client") as get_client:
        get_client.return_value.post = AsyncMock(side_effect=error("Payment unavailable"))
        with pytest.raises(error):
            await create_payment(uuid4(), Decimal("10.00"))

    for status, count in before.items():
        assert request_count(status) - count == int(status == expected)
