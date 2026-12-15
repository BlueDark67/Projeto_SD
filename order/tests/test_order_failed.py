import asyncio
from decimal import Decimal
from unittest.mock import patch

import httpx
import pytest
import storage

from main import app
from models.order import OrderStatus
from services.background_jobs import outbox_recovery_worker
from services.saga_storage import SagaState, get_saga


@pytest.mark.asyncio
async def test_confirmed_order_when_rabbitmq_unavailable(tmp_path, monkeypatch):
    database_path = str(tmp_path / "orders.db")
    monkeypatch.setattr(storage, "DATABASE_PATH", database_path)
    monkeypatch.setattr(app.state, "outbox_ready", asyncio.Event(), raising=False)
    monkeypatch.setattr("services.background_jobs.OUTBOX_POLL_INTERVAL", 0.05)
    order_data = {"event_id": 1, "quantity": 2, "email": "teste@example.com"}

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

    failed = asyncio.Event()
    recovered = asyncio.Event()
    published = asyncio.Event()

    async def publish(order):
        if not failed.is_set():
            failed.set()
            raise OSError("RabbitMQ unavailable")
        await recovered.wait()
        published.set()

    with (
        patch("main.get_ticket_price", return_value=Decimal("12.35")),
        patch("services.saga_orchestrator.reserve_inventory",
              side_effect=mock_reserve_inventory) as reserve,
        patch("services.saga_orchestrator.process_payment",
              return_value=payment_response) as payment,
        patch("services.outbox_dispatcher.publish_order_created",
              side_effect=publish) as broker,
        patch("main.app.state.reservation_slots", asyncio.Semaphore(1)),
    ):
        worker = asyncio.create_task(outbox_recovery_worker(app.state.outbox_ready))
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://order"
            ) as client:
                response = await asyncio.wait_for(client.post("/orders", json=order_data), 2)

            assert response.status_code == 201
            assert response.json()["status"] == "CONFIRMED"
            await asyncio.wait_for(failed.wait(), 2)
            order, = storage.get_all_orders()
            assert response.json()["order_id"] == str(order.order_id)
            assert order.status == OrderStatus.CONFIRMED
            assert get_saga(order.order_id)["state"] == SagaState.COMPLETED.value
            event, = storage.get_pending_outbox_events()
            assert event["order_id"] == str(order.order_id)
            assert event["event_type"] == "OrderCreated"

            recovered.set()
            await asyncio.wait_for(published.wait(), 2)
            assert storage.get_pending_outbox_events() == []
            assert broker.await_count == 2
            assert broker.await_args.args[0].order_id == order.order_id
            reserve.assert_awaited_once()
            payment.assert_awaited_once()
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            keeper = storage._keeper_connections.pop(database_path, None)
            if keeper is not None:
                keeper.close()
            storage._initialized_paths.discard(database_path)
