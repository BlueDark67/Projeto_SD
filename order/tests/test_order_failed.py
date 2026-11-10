from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

import storage
from main import app
from models.order import OrderStatus
from storage import delete_order, get_all_orders, get_order


client = TestClient(app)


def test_order_failed_when_rabbitmq_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DATABASE_PATH", str(tmp_path / "orders.db"))
    existing_orders = {order.order_id for order in get_all_orders()}

    order_data = {
        "event_id": 1,
        "quantity": 2,
        "email": "teste@example.com"
    }

    # Simular falha na publicacao do evento
    with patch(
        "main.publish_order_created",
        new_callable=AsyncMock
    ) as mock_publish:

        mock_publish.side_effect = Exception(
            "RabbitMQ unavailable"
        )

        response = client.post(
            "/orders",
            json=order_data
        )

    # Confirmar HTTP 503
    assert response.status_code == 503

    new_order_ids = {
        order.order_id for order in get_all_orders()
    } - existing_orders

    assert len(new_order_ids) == 1

    order_id = new_order_ids.pop()

    assert get_order(order_id).status == OrderStatus.FAILED

    # Confirmar que a mensagem de erro esta correta
    assert response.json()["detail"] == (
        "Message broker unavailable"
    )

    delete_order(order_id)