
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import storage

from fastapi.testclient import TestClient

from main import app
from models.order import OrderStatus
from services.saga_storage import (
    SagaState,
    get_saga,
)
from storage import (
    get_all_orders,
    get_pending_outbox_events,
)


def test_confirmed_order_when_rabbitmq_unavailable(
    tmp_path,
    monkeypatch,
):
    """
    Verifica que uma falha no RabbitMQ nao
    reverte uma compra ja confirmada.

    Fluxo:
      1. Criar Order + Saga
      2. Inventory confirma RESERVED
      3. Payment confirma SUCCESS
      4. Saga fica COMPLETED
      5. RabbitMQ falha
      6. Order permanece CONFIRMED
      7. OrderCreated permanece no Outbox
    """

    database_path = str(
        tmp_path / "orders.db"
    )

    monkeypatch.setattr(
        storage,
        "DATABASE_PATH",
        database_path,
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

    async def mock_reserve_inventory(
        order_id,
        event_id,
        quantity,
    ):
        return httpx.Response(
            status_code=200,
            json={
                "order_id": str(order_id),
                "event_id": event_id,
                "quantity": quantity,
                "status": "RESERVED",
            },
            request=httpx.Request(
                "POST",
                "http://inventory:8005/inventory/reserve",
            ),
        )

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

    try:
        with (
            patch("main.get_ticket_price", return_value=Decimal("12.35")),
            patch(
                "services.saga_orchestrator.reserve_inventory",
                new_callable=AsyncMock,
                side_effect=mock_reserve_inventory,
            ) as mock_inventory,
            patch(
                "services.saga_orchestrator.process_payment",
                new_callable=AsyncMock,
                return_value=payment_response,
            ) as mock_payment,
            patch(
                "main.dispatch_pending_outbox_events",
                new_callable=AsyncMock,
                side_effect=OSError(
                    "RabbitMQ unavailable"
                ),
            ) as mock_dispatch,
        ):

            client = TestClient(app)

            response = client.post(
                "/orders",
                json=order_data,
            )

        # A publicacao falhou, logo o endpoint
        # devolve HTTP 503.
        assert response.status_code == 503

        assert (
            "publication is pending"
            in response.json()["detail"]
        )

        # Inventory, Payment e Outbox foram
        # chamados uma vez.
        mock_inventory.assert_awaited_once()
        mock_payment.assert_awaited_once()
        mock_dispatch.assert_awaited_once()

        # Encontrar a encomenda criada neste teste.
        new_orders = [
            order
            for order in get_all_orders()
            if order.order_id not in existing_orders
        ]

        assert len(new_orders) == 1

        saved_order = new_orders[0]

        # O pagamento foi confirmado:
        # nao podemos reverter a encomenda.
        assert saved_order.status == (
            OrderStatus.CONFIRMED
        )

        # A Saga foi concluida.
        saga = get_saga(
            saved_order.order_id
        )

        assert saga is not None

        assert saga["state"] == (
            SagaState.COMPLETED.value
        )

        # OrderCreated continua persistido
        # para publicacao posterior.
        pending_events = get_pending_outbox_events()

        order_events = [
            event
            for event in pending_events
            if (
                event["order_id"]
                == str(saved_order.order_id)
                and event["event_type"]
                == "OrderCreated"
            )
        ]

        assert len(order_events) == 1

    finally:
        keeper = storage._keeper_connections.pop(
            database_path,
            None,
        )

        if keeper is not None:
            keeper.close()

        storage._initialized_paths.discard(
            database_path
        )
