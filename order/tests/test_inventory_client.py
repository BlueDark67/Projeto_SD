
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio

from clients import inventory_client


@pytest_asyncio.fixture(autouse=True)
async def cleanup_inventory_client():
    yield
    await inventory_client.close_inventory_client()


@pytest.mark.asyncio
async def test_reserve_and_release_share_client(mock_inventory):
    order_id = uuid4()
    await inventory_client.reserve_inventory(order_id, 1, 1)
    client = inventory_client._client
    await inventory_client.release_inventory(order_id)
    assert inventory_client._client is client
    assert not client.is_closed
    await inventory_client.close_inventory_client()
    assert client.is_closed
    assert inventory_client._client is None


@pytest.fixture
def mock_inventory(monkeypatch):
    requests = []

    def make_response(request):
        requests.append(request)

        if request.url.path.endswith("/reserve"):
            return httpx.Response(
                200,
                json={
                    "status": "RESERVED",
                },
            )

        if request.url.path.endswith("/release"):
            return httpx.Response(
                200,
                json={
                    "status": "RELEASED",
                },
            )

        return httpx.Response(404)

    transport = httpx.MockTransport(make_response)
    original_client = httpx.AsyncClient

    def client_factory(*args, **kwargs):
        kwargs["transport"] = transport
        return original_client(*args, **kwargs)

    monkeypatch.setattr(
        inventory_client,
        "HttpxAiohttpClient",
        client_factory,
    )

    return requests


@pytest.mark.asyncio
async def test_reserve_inventory_success(mock_inventory):
    order_id = uuid4()

    response = await inventory_client.reserve_inventory(
        order_id=order_id,
        event_id=1,
        quantity=2,
    )

    assert response.status_code == 200
    assert response.json()["status"] == "RESERVED"

    assert mock_inventory[0].url.path == "/inventory/reserve"

    import json
    payload = json.loads(mock_inventory[0].content)

    assert payload == {
        "order_id": str(order_id),
        "event_id": 1,
        "quantity": 2,
    }


@pytest.mark.asyncio
async def test_release_inventory_success(mock_inventory):
    order_id = uuid4()

    response = await inventory_client.release_inventory(order_id)

    assert response.status_code == 200
    assert response.json()["status"] == "RELEASED"

    import json
    payload = json.loads(mock_inventory[0].content)

    assert payload == {"order_id": str(order_id)}


@pytest.mark.asyncio
async def test_inventory_insufficient_stock(monkeypatch):
    def handler(request):
        return httpx.Response(
            409,
            json={
                "detail": {
                    "code": "INSUFFICIENT_STOCK",
                    "message": "Not enough tickets available",
                }
            },
        )

    transport = httpx.MockTransport(handler)
    original_client = httpx.AsyncClient

    monkeypatch.setattr(
        inventory_client,
        "HttpxAiohttpClient",
        lambda **kwargs: original_client(
            transport=transport,
            **kwargs,
        ),
    )

    response = await inventory_client.reserve_inventory(
        uuid4(), 1, 10
    )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == (
        "INSUFFICIENT_STOCK"
    )


@pytest.mark.asyncio
async def test_inventory_network_error(monkeypatch):
    def handler(request):
        raise httpx.ConnectError(
            "Inventory unavailable",
            request=request,
        )

    transport = httpx.MockTransport(handler)
    original_client = httpx.AsyncClient

    monkeypatch.setattr(
        inventory_client,
        "HttpxAiohttpClient",
        lambda **kwargs: original_client(
            transport=transport,
            **kwargs,
        ),
    )

    with pytest.raises(httpx.ConnectError):
        await inventory_client.reserve_inventory(
            uuid4(), 1, 2
        )
