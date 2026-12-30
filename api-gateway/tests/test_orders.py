
import json
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
from prometheus_client.parser import (
    text_string_to_metric_families,
)

from main import app
from services import order_service
from services.order_service import ORDER_TIMEOUT


ORDER = {
    "order_id": "189cafce-d34e-4076-854e-e69e91336795",
    "customer_id": "2e135a96-f391-4d91-bd02-829ebcf73761",
    "event_id": 1,
    "quantity": 2,
    "email": "customer@example.com",
    "created_at": "2026-11-12T16:00:00+00:00",
    "total_amount": "20.00",
    "status": "PENDING",
}


@pytest.fixture
def order_http(monkeypatch):
    respond = Mock(
        return_value=httpx.Response(
            200,
            json=ORDER,
        )
    )

    async_client = httpx.AsyncClient
    transport = httpx.MockTransport(respond)

    monkeypatch.setattr(
        order_service.httpx,
        "AsyncClient",
        lambda **kwargs: async_client(
            transport=transport,
            **kwargs,
        ),
    )

    monkeypatch.setattr(
        order_service,
        "ORDER_URL",
        "http://order:8002",
    )

    return respond


@pytest.fixture
def client(order_http):
    with TestClient(app) as test_client:
        yield test_client


def test_order_lookup_preserves_payload_and_uses_expected_url(
    client,
    order_http,
):
    response = client.get(
        f"/orders/{ORDER['order_id']}"
    )

    assert response.status_code == 200
    assert response.json() == ORDER

    order_http.assert_called_once()

    request = order_http.call_args.args[0]

    assert request.method == "GET"

    assert str(request.url) == (
        f"http://order:8002/orders/{ORDER['order_id']}"
    )

    # O timeout deve corresponder a configuracao
    # efetiva, e nao a um valor fixo.
    assert all(
        value == ORDER_TIMEOUT
        for value in request.extensions["timeout"].values()
    )


@pytest.mark.parametrize(
    "order_id",
    ["abc", "0", "189cafce-d34e-4076"],
)
def test_invalid_uuid_does_not_call_order(
    client,
    order_http,
    order_id,
):
    response = client.get(
        f"/orders/{order_id}"
    )

    assert response.status_code == 422
    order_http.assert_not_called()


@pytest.mark.parametrize(
    ("status", "detail"),
    [
        (404, "Order not found"),
        (503, "Order storage unavailable"),
    ],
)
def test_order_http_error_status_and_body_are_preserved(
    client,
    order_http,
    status,
    detail,
):
    order_http.return_value = httpx.Response(
        status,
        json={"detail": detail},
    )

    response = client.get(
        f"/orders/{ORDER['order_id']}"
    )

    assert response.status_code == status
    assert response.json() == {
        "detail": detail
    }


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError,
        httpx.ReadTimeout,
    ],
)
def test_order_connection_failure_returns_503(
    client,
    order_http,
    error,
):
    order_http.side_effect = error(
        "Order unavailable"
    )

    response = client.get(
        f"/orders/{ORDER['order_id']}"
    )

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Order service unavailable"
    }


def test_order_lookup_does_not_use_redis_rate_limiter(
    client,
    order_http,
):
    with patch.object(
        client.app.state.redis,
        "eval",
        new_callable=AsyncMock,
    ) as limit:
        response = client.get(
            f"/orders/{ORDER['order_id']}"
        )

    assert response.status_code == 200
    limit.assert_not_awaited()


@pytest.mark.parametrize(
    "peer,expected_ip",
    [("10.42.1.3", "192.0.2.10"), ("10.42.2.7", "192.0.2.10"), ("192.0.2.5", "192.0.2.5")],
)
def test_limit_key_uses_forwarded_ip_only_from_trusted_proxy(order_http, peer, expected_ip):
    proxied = ProxyHeadersMiddleware(app, trusted_hosts="10.42.0.0/16")
    with TestClient(proxied, client=(peer, 12345)) as proxy_client:
        with patch.object(app.state.redis, "eval", new_callable=AsyncMock, return_value=[6, 1]) as limit:
            response = proxy_client.post(
                "/orders", json={}, headers={"X-Forwarded-For": "192.0.2.10"}
            )
        assert response.status_code == 429
        assert limit.await_args.args[2] == f"ticketmei:orders:rate:{expected_ip}"
        order_http.assert_not_called()


def test_order_creation_still_forwards_body_and_returns_202(
    client,
    order_http,
):
    """
    Testa a preservacao do estado devolvido
    pelo Order, incluindo HTTP 202.
    """

    body = {
        "event_id": 1,
        "quantity": 2,
        "email": "customer@example.com",
    }

    order_http.return_value = httpx.Response(
        202,
        json=ORDER,
    )

    with patch.object(
        client.app.state.redis,
        "eval",
        new_callable=AsyncMock,
        return_value=[1, 1],
    ) as limit:
        response = client.post(
            "/orders",
            json=body,
        )

    assert response.status_code == 202
    assert response.json() == ORDER

    request = order_http.call_args.args[0]

    assert request.method == "POST"
    assert str(request.url) == (
        "http://order:8002/orders"
    )

    assert json.loads(request.content) == body

    limit.assert_awaited_once()


@pytest.mark.parametrize(
    ("upstream_status", "order_status"),
    [
        (201, "CONFIRMED"),
        (409, "FAILED"),
        (503, "PENDING"),
    ],
)
def test_gateway_preserves_saga_response(
    client,
    order_http,
    upstream_status,
    order_status,
):
    """
    O Gateway deve encaminhar a resposta
    do Order sem alterar o HTTP status
    nem o estado da encomenda.
    """

    body = {
        "event_id": 1,
        "quantity": 2,
        "email": "customer@example.com",
    }

    upstream_body = {
        "order_id": ORDER["order_id"],
        "status": order_status,
    }

    order_http.return_value = httpx.Response(
        upstream_status,
        json=upstream_body,
    )

    with patch.object(
        client.app.state.redis,
        "eval",
        new_callable=AsyncMock,
        return_value=[1, 1],
    ):
        response = client.post(
            "/orders",
            json=body,
        )

    assert response.status_code == upstream_status
    assert response.json() == upstream_body

    order_http.assert_called_once()


def test_order_lookup_metrics_group_different_uuids(
    client,
    order_http,
):
    def lookup_samples():
        return {
            sample.name: sample.value
            for family in text_string_to_metric_families(
                client.get("/metrics").text
            )
            for sample in family.samples
            if (
                sample.labels.get("endpoint")
                == "/orders/{order_id}"
                and sample.name in {
                    "gateway_requests_total",
                    "gateway_request_duration_seconds_count",
                }
                and sample.labels.get(
                    "http_status",
                    "200",
                ) == "200"
            )
        }

    before = lookup_samples()

    order_ids = [
        ORDER["order_id"],
        str(uuid4()),
    ]

    for order_id in order_ids:
        assert client.get(
            f"/orders/{order_id}"
        ).status_code == 200

    after = lookup_samples()

    for metric in (
        "gateway_requests_total",
        "gateway_request_duration_seconds_count",
    ):
        assert after[metric] == (
            before.get(metric, 0) + 2
        )

    metrics = client.get("/metrics").text

    for order_id in order_ids:
        assert (
            f'endpoint="/orders/{order_id}"'
            not in metrics
        )
