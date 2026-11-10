from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

import storage
from models.order import OrderResponse, OrderStatus
from storage import get_order, save_order


def test_order_is_persisted_and_loaded_from_database(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DATABASE_PATH", str(tmp_path / "orders.db"))
    order = OrderResponse(
        order_id=uuid4(),
        customer_id=uuid4(),
        event_id=1,
        quantity=2,
        email="customer@example.com",
        created_at=datetime.now(timezone.utc),
        total_amount=Decimal("20.00"),
        status=OrderStatus.PENDING,
    )

    save_order(order)

    assert get_order(order.order_id) == order
