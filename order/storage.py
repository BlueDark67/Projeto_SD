import os
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import UUID

from models.order import OrderResponse


DATABASE_PATH = os.getenv("ORDER_DATABASE_PATH", "data/orders.db")


def _connect() -> sqlite3.Connection:
    if DATABASE_PATH != ":memory:":
        Path(DATABASE_PATH).parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(DATABASE_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS orders (
            order_id TEXT PRIMARY KEY,
            customer_id TEXT NOT NULL,
            event_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL,
            email TEXT NOT NULL,
            created_at TEXT NOT NULL,
            total_amount TEXT NOT NULL,
            status TEXT NOT NULL
        )
        """
    )
    connection.commit()
    return connection


def save_order(order: OrderResponse) -> None:
    with closing(_connect()) as connection:
        with connection:
            connection.execute(
                """
                INSERT INTO orders (
                    order_id, customer_id, event_id, quantity, email,
                    created_at, total_amount, status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(order_id) DO UPDATE SET
                    customer_id = excluded.customer_id,
                    event_id = excluded.event_id,
                    quantity = excluded.quantity,
                    email = excluded.email,
                    created_at = excluded.created_at,
                    total_amount = excluded.total_amount,
                    status = excluded.status
                """,
                (
                    str(order.order_id),
                    str(order.customer_id),
                    order.event_id,
                    order.quantity,
                    str(order.email),
                    order.created_at.isoformat(),
                    str(order.total_amount),
                    order.status.value,
                ),
            )


def get_order(order_id: UUID) -> OrderResponse | None:
    with closing(_connect()) as connection:
        row = connection.execute(
            "SELECT * FROM orders WHERE order_id = ?",
            (str(order_id),),
        ).fetchone()

    return OrderResponse.model_validate(dict(row)) if row else None


def get_all_orders() -> list[OrderResponse]:
    with closing(_connect()) as connection:
        rows = connection.execute(
            "SELECT * FROM orders ORDER BY created_at, order_id"
        ).fetchall()

    return [OrderResponse.model_validate(dict(row)) for row in rows]


def delete_order(order_id: UUID) -> None:
    with closing(_connect()) as connection:
        with connection:
            connection.execute(
                "DELETE FROM orders WHERE order_id = ?",
                (str(order_id),),
            )
