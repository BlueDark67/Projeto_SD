
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from fastapi.testclient import TestClient

import storage

from main import app
from models.order import OrderStatus
from storage import get_all_orders, get_order


client = TestClient(app)


def test_confirmed_order_when_rabbitmq_unavailable(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(
        storage,
        "DATABASE_PATH",
        str(tmp_path / "orders.db"),
    )

    existing_orders = {
        order.order_id
        for order in get_all_orders()
    }

    order_data = {
        "event_id": 1,
        "quantity": 2,
        "email": "teste@example.com",
    }

    payment_response = httpx.Response(
        status_code=201,
        json={
            "status": "SUCCESS",
        },
        request=httpx.Request(
            "POST",
            "http://payment:8004/payments",
        ),
    )

    with (
        patch(
            "main.process_payment",
            new_callable=AsyncMock,
        ) as mock_payment,
        patch(
            "services.outbox_dispatcher.publish_order_created",
            new_callable=AsyncMock,
        ) as mock_publish,
    ):
        mock_payment.return_value = payment_response

        mock_publish.side_effect = RuntimeError(
            "RabbitMQ unavailable"
        )

        response = client.post(
            "/orders",
            json=order_data,
        )

    assert response.status_code == 503

    new_orders = {
        order.order_id: order
        for order in get_all_orders()
        if order.order_id not in existing_orders
    }

    assert len(new_orders) == 1

    order_id = next(iter(new_orders))

    persisted_order = get_order(order_id)

    assert persisted_order is not None

    # O pagamento foi aprovado.
    # A compra não pode ser marcada como FAILED.
    assert persisted_order.status == OrderStatus.CONFIRMED

    assert response.json()["detail"] == (
        "Payment confirmed but "
        "message publication failed"
    )

    mock_payment.assert_awaited_once()
    mock_publish.assert_awaited_once()
