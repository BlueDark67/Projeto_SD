
import os
import sqlite3

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from uuid import UUID

from models.order import (
    OrderResponse,
    OrderStatus,
)


DATABASE_PATH = os.getenv(
    "ORDER_DATABASE_PATH",
    "data/orders.db",
)


JOURNAL_MODE = os.getenv("SQLITE_JOURNAL_MODE", "WAL").upper()
if JOURNAL_MODE not in {"WAL", "DELETE"}:
    raise ValueError("SQLITE_JOURNAL_MODE must be DELETE or WAL")

# Bases de dados cujo esquema ja foi preparado neste processo.
_initialized_paths: set[str] = set()

# Uma ligacao WAL livre por base. Durante o uso pertence a uma unica operacao.
_connection_lock = Lock()
_keeper_connections: dict[str, sqlite3.Connection] = {}


def _initialize_schema(connection: sqlite3.Connection) -> None:

    mode = connection.execute(f"PRAGMA journal_mode={JOURNAL_MODE}").fetchone()[0]
    if DATABASE_PATH != ":memory:" and mode.upper() != JOURNAL_MODE:
        raise sqlite3.OperationalError(f"Could not enable {JOURNAL_MODE} journal")

    # -----------------------------------------
    # ORDERS
    # -----------------------------------------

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

    # -----------------------------------------
    # TRANSACTIONAL OUTBOX
    # -----------------------------------------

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

    # Eventos pendentes: consulta feita a cada pedido.
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_outbox_pending
        ON outbox_events(id)
        WHERE published_at IS NULL
        """
    )

    # -----------------------------------------
    # SAGA TRANSACTIONS - PARTE II, FASE 2
    # -----------------------------------------

    # Guarda o progresso da Saga por encomenda.
    #
    # Cada order_id so pode ter uma Saga.
    # Os estados permitem recuperar operacoes
    # interrompidas por falhas ou reinicios.
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS saga_transactions (
            order_id TEXT PRIMARY KEY,

            state TEXT NOT NULL CHECK (
                state IN (
                    'RESERVE_PENDING',
                    'RESERVATION_UNKNOWN',
                    'RESERVED',
                    'PAYMENT_PENDING',
                    'PAYMENT_UNKNOWN',
                    'COMPENSATION_PENDING',
                    'COMPLETED',
                    'ABORTED'
                )
            ),

            last_error TEXT,

            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,

            FOREIGN KEY (order_id)
                REFERENCES orders(order_id)
                ON DELETE CASCADE
        )
        """
    )

    # Permite encontrar rapidamente Sagas
    # que ainda precisam de ser processadas.
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_saga_active
        ON saga_transactions(state, updated_at)
        WHERE state NOT IN ('COMPLETED', 'ABORTED')
        """
    )

    # -----------------------------------------
    # SAGA LEASES - CONTROLO DE CONCORRENCIA
    # -----------------------------------------

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS saga_leases (
            order_id TEXT PRIMARY KEY,
            owner_token TEXT NOT NULL,
            expires_at_ms INTEGER NOT NULL,
            FOREIGN KEY (order_id)
                REFERENCES saga_transactions(order_id)
                ON DELETE CASCADE
        )
        """
    )

    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_saga_leases_expiry
        ON saga_leases(expires_at_ms)
        """
    )

    connection.commit()


def _connect() -> sqlite3.Connection:

    if DATABASE_PATH != ":memory:":
        Path(DATABASE_PATH).parent.mkdir(
            parents=True,
            exist_ok=True,
        )

    connection = sqlite3.connect(
        DATABASE_PATH,
        timeout=10,
        check_same_thread=False,
    )

    connection.row_factory = sqlite3.Row

    try:

        connection.execute(
            "PRAGMA foreign_keys = ON"
        )

        sync_mode = "FULL" if JOURNAL_MODE == "DELETE" else "NORMAL"
        connection.execute(f"PRAGMA synchronous={sync_mode}")

        # ":memory:" e uma base nova a cada ligacao.
        if (
            DATABASE_PATH == ":memory:"
            or DATABASE_PATH not in _initialized_paths
        ):
            _initialize_schema(connection)
            _initialized_paths.add(DATABASE_PATH)

        return connection

    except Exception:

        connection.close()
        raise


@contextmanager
def order_connection():
    """Reutiliza a ligacao e os statements sem partilhar transacoes."""
    path = DATABASE_PATH
    with _connection_lock:
        connection = _keeper_connections.pop(path, None)
    if connection is None:
        connection = _connect()

    try:
        yield connection
    finally:
        # Os blocos "with connection" fazem commit ou rollback antes da devolucao.
        # Nunca manter a ligacao ocupada durante uma chamada HTTP ou RabbitMQ.
        if JOURNAL_MODE == "WAL" and path != ":memory:" and not connection.in_transaction:
            with _connection_lock:
                if path not in _keeper_connections:
                    _keeper_connections[path] = connection
                    connection = None
        if connection is not None:
            connection.close()


# -----------------------------------------
# ORDER STORAGE
# -----------------------------------------


def save_order(
    order: OrderResponse,
) -> None:

    with order_connection() as connection:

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

    with order_connection() as connection:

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

    with order_connection() as connection:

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

    with order_connection() as connection:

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

    with order_connection() as connection:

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
    OrderCreated numa unica transacao SQLite.

    Se alguma operacao falhar, toda a
    transacao e revertida.
    """

    now = datetime.now(
        timezone.utc
    ).isoformat()

    with order_connection() as connection:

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


def get_pending_outbox_events(limit: int = -1) -> list[dict]:
    """Devolve os eventos pendentes por ordem de criacao (-1 para todos)."""

    with order_connection() as connection:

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
            LIMIT ?
            """,
            (limit,),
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
    apos confirmacao do RabbitMQ.
    """

    now = datetime.now(
        timezone.utc
    ).isoformat()

    with order_connection() as connection:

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
