
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from unittest.mock import AsyncMock, patch

import httpx

from services.reconciliation import reconcile_order

import storage

from models.order import OrderResponse, OrderStatus
from storage import (
    get_orders_by_status,
    save_order,
)


def test_get_pending_orders(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(
        storage,
        "DATABASE_PATH",
        str(tmp_path / "orders.db"),
    )

    pending_order = OrderResponse(
        order_id=uuid4(),
        customer_id=uuid4(),
        event_id=1,
        quantity=1,
        email="pending@example.com",
        created_at=datetime.now(timezone.utc),
        total_amount=Decimal("10.00"),
        status=OrderStatus.PENDING,
    )

    confirmed_order = OrderResponse(
        order_id=uuid4(),
        customer_id=uuid4(),
        event_id=1,
        quantity=2,
        email="confirmed@example.com",
        created_at=datetime.now(timezone.utc),
        total_amount=Decimal("20.00"),
        status=OrderStatus.CONFIRMED,
    )

    save_order(pending_order)
    save_order(confirmed_order)

    pending_orders = get_orders_by_status(
        OrderStatus.PENDING
    )

    assert len(pending_orders) == 1

    assert (
        pending_orders[0].order_id
        == pending_order.order_id
    )

    assert (
        pending_orders[0].status
        == OrderStatus.PENDING
    )


import pytest


@pytest.mark.asyncio
async def test_reconcile_pending_payment_success(
    tmp_path,
    monkeypatch,
):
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
        email="reconcile@example.com",
        created_at=datetime.now(timezone.utc),
        total_amount=Decimal("10.00"),
        status=OrderStatus.PENDING,
    )

    save_order(order)

    payment_response = httpx.Response(
        status_code=200,
        json={"status": "SUCCESS"},
        request=httpx.Request(
            "POST",
            "http://payment:8004/payments",
        ),
    )

    with (
        patch(
            "services.reconciliation.process_payment",
            new_callable=AsyncMock,
        ) as mock_payment,
        patch(
            "services.outbox_dispatcher.publish_order_created",
            new_callable=AsyncMock,
        ) as mock_publish,
    ):
        mock_payment.return_value = payment_response

        result = await reconcile_order(order)

    assert result is True

    persisted = storage.get_order(order.order_id)

    assert persisted.status == OrderStatus.CONFIRMED

    mock_payment.assert_awaited_once_with(
        order_id=order.order_id,
        amount=order.total_amount,
    )

    mock_publish.assert_awaited_once()


@pytest.mark.asyncio
async def test_reconcile_payment_timeout(
    tmp_path,
    monkeypatch,
):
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
        email="timeout@example.com",
        created_at=datetime.now(timezone.utc),
        total_amount=Decimal("10.00"),
        status=OrderStatus.PENDING,
    )

    save_order(order)

    with (
        patch(
            "services.reconciliation.process_payment",
            new_callable=AsyncMock,
        ) as mock_payment,
        patch(
            "services.outbox_dispatcher.publish_order_created",
            new_callable=AsyncMock,
        ) as mock_publish,
    ):
        mock_payment.side_effect = httpx.ReadTimeout(
            "Payment timeout"
        )

        result = await reconcile_order(order)

    assert result is False

    persisted = storage.get_order(order.order_id)

    assert persisted.status == OrderStatus.PENDING

    mock_publish.assert_not_awaited()
