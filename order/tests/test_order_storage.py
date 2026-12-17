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


def test_wal_reuses_only_idle_connections(tmp_path, monkeypatch):
    path = str(tmp_path / "reuse.db")
    monkeypatch.setattr(storage, "DATABASE_PATH", path)
    monkeypatch.setattr(storage, "JOURNAL_MODE", "WAL")

    try:
        with storage.order_connection() as first:
            first.execute("CREATE TABLE probe (value INTEGER)")
        with storage.order_connection() as writer:
            assert writer is first
            with writer:
                writer.execute("INSERT INTO probe VALUES (1)")
                with storage.order_connection() as reader:
                    assert reader is not writer
                    assert reader.execute("SELECT COUNT(*) FROM probe").fetchone()[0] == 0
        with storage.order_connection() as reader:
            assert reader.execute("SELECT COUNT(*) FROM probe").fetchone()[0] == 1
    finally:
        keeper = storage._keeper_connections.pop(path, None)
        if keeper is not None:
            keeper.close()
        storage._initialized_paths.discard(path)
