
import os
import sqlite3

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from models.order import (
    OrderResponse,
    OrderStatus,
)


DATABASE_PATH = os.getenv(
    "ORDER_DATABASE_PATH",
    "data/orders.db",
)


def _connect() -> sqlite3.Connection:

    if DATABASE_PATH != ":memory:":
        Path(DATABASE_PATH).parent.mkdir(
            parents=True,
            exist_ok=True,
        )

    connection = sqlite3.connect(
        DATABASE_PATH,
        timeout=10,
    )

    connection.row_factory = sqlite3.Row

    try:

        connection.execute(
            "PRAGMA foreign_keys = ON"
        )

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

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS outbox_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                created_at TEXT NOT NULL,
                published_at TEXT,

                UNIQUE(order_id, event_type),

                FOREIGN KEY(order_id)
                    REFERENCES orders(order_id)
                    ON DELETE CASCADE
            )
            """
        )

        connection.commit()

        return connection

    except Exception:

        connection.close()
        raise


def save_order(
    order: OrderResponse,
) -> None:

    with closing(_connect()) as connection:

        with connection:

            connection.execute(
                """
                INSERT INTO orders (
                    order_id,
                    customer_id,
                    event_id,
                    quantity,
                    email,
                    created_at,
                    total_amount,
                    status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)

                ON CONFLICT(order_id)
                DO UPDATE SET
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


def get_order(
    order_id: UUID,
) -> OrderResponse | None:

    with closing(_connect()) as connection:

        row = connection.execute(
            """
            SELECT *
            FROM orders
            WHERE order_id = ?
            """,
            (str(order_id),),
        ).fetchone()

    if row is None:
        return None

    return OrderResponse.model_validate(
        dict(row)
    )


def get_all_orders() -> list[OrderResponse]:

    with closing(_connect()) as connection:

        rows = connection.execute(
            """
            SELECT *
            FROM orders
            ORDER BY created_at, order_id
            """
        ).fetchall()

    return [
        OrderResponse.model_validate(
            dict(row)
        )
        for row in rows
    ]


def delete_order(
    order_id: UUID,
) -> None:

    with closing(_connect()) as connection:

        with connection:

            connection.execute(
                """
                DELETE FROM orders
                WHERE order_id = ?
                """,
                (str(order_id),),
            )


def get_orders_by_status(
    status: OrderStatus,
) -> list[OrderResponse]:

    with closing(_connect()) as connection:

        rows = connection.execute(
            """
            SELECT *
            FROM orders
            WHERE status = ?
            ORDER BY created_at, order_id
            """,
            (status.value,),
        ).fetchall()

    return [
        OrderResponse.model_validate(
            dict(row)
        )
        for row in rows
    ]


# -----------------------------------------
# TRANSACTIONAL OUTBOX
# -----------------------------------------


def confirm_order_with_outbox(
    order: OrderResponse,
) -> None:
    """
    Confirma uma compra e regista o evento
    OrderCreated numa única transação SQLite.

    Se alguma operação falhar, toda a
    transação é revertida.
    """

    now = datetime.now(
        timezone.utc
    ).isoformat()

    with closing(_connect()) as connection:

        with connection:

            cursor = connection.execute(
                """
                UPDATE orders
                SET status = ?
                WHERE order_id = ?
                  AND status IN (?, ?)
                """,
                (
                    OrderStatus.CONFIRMED.value,
                    str(order.order_id),
                    OrderStatus.PENDING.value,
                    OrderStatus.CONFIRMED.value,
                ),
            )

            if cursor.rowcount != 1:

                raise ValueError(
                    "Order does not exist "
                    "or cannot be confirmed"
                )

            connection.execute(
                """
                INSERT OR IGNORE INTO outbox_events (
                    order_id,
                    event_type,
                    created_at,
                    published_at
                )
                VALUES (?, ?, ?, NULL)
                """,
                (
                    str(order.order_id),
                    "OrderCreated",
                    now,
                ),
            )

    order.status = OrderStatus.CONFIRMED


def get_pending_outbox_events() -> list[dict]:
    """
    Devolve todos os eventos ainda
    não publicados no RabbitMQ.
    """

    with closing(_connect()) as connection:

        rows = connection.execute(
            """
            SELECT
                id,
                order_id,
                event_type,
                created_at
            FROM outbox_events
            WHERE published_at IS NULL
            ORDER BY id
            """
        ).fetchall()

    return [
        dict(row)
        for row in rows
    ]


def mark_outbox_event_published(
    event_id: int,
) -> None:
    """
    Marca um evento como publicado
    após confirmação do RabbitMQ.
    """

    now = datetime.now(
        timezone.utc
    ).isoformat()

    with closing(_connect()) as connection:

        with connection:

            connection.execute(
                """
                UPDATE outbox_events
                SET published_at = ?
                WHERE id = ?
                  AND published_at IS NULL
                """,
                (
                    now,
                    event_id,
                ),
            )
