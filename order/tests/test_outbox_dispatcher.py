
import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

import storage

from models.order import OrderResponse, OrderStatus
from services.background_jobs import outbox_recovery_worker
from services.outbox_dispatcher import (
    dispatch_pending_outbox_events,
)
from storage import (
    confirm_order_with_outbox,
    get_pending_outbox_events,
    save_order,
)


@pytest.fixture
def confirmed_order(tmp_path, monkeypatch):

    monkeypatch.setattr(
        storage,
        "DATABASE_PATH",
        str(tmp_path / "orders.db"),
    )

    order = OrderResponse(
        order_id=uuid4(),
        customer_id=uuid4(),
        event_id=1,
        quantity=1,
        email="dispatcher@example.com",
        created_at=datetime.now(timezone.utc),
        total_amount=Decimal("10.00"),
        status=OrderStatus.PENDING,
    )

    save_order(order)
    confirm_order_with_outbox(order)

    return order


@pytest.mark.asyncio
async def test_worker_drains_backlog_in_batches_without_new_orders(
    confirmed_order, monkeypatch,
):
    monkeypatch.setattr("services.outbox_dispatcher.OUTBOX_BATCH_SIZE", 2)
    for _ in range(2):
        order = confirmed_order.model_copy(update={"order_id": uuid4()})
        save_order(order)
        confirm_order_with_outbox(order)

    pending = []
    done = asyncio.Event()

    async def publish(order):
        pending.append(len(get_pending_outbox_events()))
        if len(pending) == 3:
            done.set()
        await asyncio.sleep(0)

    with patch("services.outbox_dispatcher.publish_order_created", publish):
        worker = asyncio.create_task(outbox_recovery_worker(asyncio.Event()))
        try:
            await asyncio.wait_for(done.wait(), timeout=2)
            assert pending == [3, 3, 1]
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)


@pytest.mark.asyncio
async def test_dispatcher_publishes_pending_event(
    confirmed_order,
):

    with patch(
        "services.outbox_dispatcher.publish_order_created",
        new_callable=AsyncMock,
    ) as mock_publish:

        result = await dispatch_pending_outbox_events()

    assert result == {
        "published": 1,
        "failed": 0,
    }

    assert get_pending_outbox_events() == []

    mock_publish.assert_awaited_once()

    published_order = mock_publish.await_args.args[0]

    assert published_order.order_id == confirmed_order.order_id


@pytest.mark.asyncio
async def test_dispatcher_preserves_event_on_failure(
    confirmed_order,
):

    with patch(
        "services.outbox_dispatcher.publish_order_created",
        new_callable=AsyncMock,
    ) as mock_publish:

        mock_publish.side_effect = RuntimeError(
            "RabbitMQ unavailable"
        )

        result = await dispatch_pending_outbox_events()

    assert result == {
        "published": 0,
        "failed": 1,
    }

    events = get_pending_outbox_events()

    assert len(events) == 1

    assert events[0]["order_id"] == str(
        confirmed_order.order_id
    )


@pytest.mark.asyncio
async def test_dispatcher_recovers_after_failure(
    confirmed_order,
):

    with patch(
        "services.outbox_dispatcher.publish_order_created",
        new_callable=AsyncMock,
    ) as mock_publish:

        mock_publish.side_effect = RuntimeError(
            "RabbitMQ unavailable"
        )

        first_result = await dispatch_pending_outbox_events()

        assert first_result["failed"] == 1

        assert len(get_pending_outbox_events()) == 1

        # Simular recuperação do RabbitMQ.
        mock_publish.side_effect = None

        second_result = await dispatch_pending_outbox_events()

    assert second_result == {
        "published": 1,
        "failed": 0,
    }

    assert get_pending_outbox_events() == []

    assert mock_publish.await_count == 2
