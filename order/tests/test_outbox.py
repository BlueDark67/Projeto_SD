
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest

import storage

from models.order import OrderResponse, OrderStatus

from storage import (
    save_order,
    get_order,
    confirm_order_with_outbox,
    get_pending_outbox_events,
    mark_outbox_event_published,
)


@pytest.fixture
def sample_order(tmp_path, monkeypatch):

    monkeypatch.setattr(
        storage,
        "DATABASE_PATH",
        str(tmp_path / "orders.db"),
    )

    order = OrderResponse(
        order_id=uuid4(),
        customer_id=uuid4(),
        event_id=1,
        quantity=2,
        email="outbox@example.com",
        created_at=datetime.now(timezone.utc),
        total_amount=Decimal("20.00"),
        status=OrderStatus.PENDING,
    )

    save_order(order)

    return order


def test_confirm_order_creates_outbox_event(
    sample_order,
):

    confirm_order_with_outbox(
        sample_order
    )

    persisted = get_order(
        sample_order.order_id
    )

    assert persisted.status == OrderStatus.CONFIRMED

    events = get_pending_outbox_events()

    assert len(events) == 1

    assert events[0]["order_id"] == str(
        sample_order.order_id
    )

    assert events[0]["event_type"] == "OrderCreated"


def test_outbox_event_marked_as_published(
    sample_order,
):

    confirm_order_with_outbox(
        sample_order
    )

    events = get_pending_outbox_events()

    event_id = events[0]["id"]

    mark_outbox_event_published(
        event_id
    )

    remaining = get_pending_outbox_events()

    assert len(remaining) == 0


def test_duplicate_confirmation_does_not_duplicate_event(
    sample_order,
):

    confirm_order_with_outbox(
        sample_order
    )

    confirm_order_with_outbox(
        sample_order
    )

    events = get_pending_outbox_events()

    assert len(events) == 1


def test_missing_order_does_not_create_outbox_event(
    sample_order,
):

    nonexistent_order = sample_order.model_copy(
        update={
            "order_id": uuid4(),
        }
    )

    with pytest.raises(ValueError):

        confirm_order_with_outbox(
            nonexistent_order
        )

    events = get_pending_outbox_events()

    assert len(events) == 0
