from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from main import app, orders
from models.order import OrderStatus


client = TestClient(app)


def test_order_failed_when_rabbitmq_unavailable():

    # Guardar os IDs existentes antes do teste
    existing_orders = set(orders.keys())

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

    # Confirmar que surgiu uma nova compra
    new_order_ids = set(orders.keys()) - existing_orders

    assert len(new_order_ids) == 1

    order_id = new_order_ids.pop()

    # Confirmar o estado FAILED
    assert orders[order_id].status == OrderStatus.FAILED

    # Confirmar que a mensagem de erro esta correta
    assert response.json()["detail"] == (
        "Message broker unavailable"
    )

    # Remover apenas a compra criada pelo teste
    del orders[order_id]