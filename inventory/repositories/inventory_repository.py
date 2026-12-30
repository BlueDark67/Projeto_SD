import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from model.inventory import Release, Reservation, ReserveRequest, Stock, StockSet


class StockInUse(Exception):
    pass


class ReservationRefused(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class InventoryRepository:
    def __init__(self, database_path: str | Path):
        if not str(database_path).strip() or str(database_path) == ":memory:":
            raise ValueError("Inventory requires a persistent database file path")
        self.database_path = Path(database_path)
        self.journal_mode = os.getenv("SQLITE_JOURNAL_MODE", "WAL").upper()
        if self.journal_mode not in {"DELETE", "WAL"}:
            raise ValueError("SQLITE_JOURNAL_MODE must be DELETE or WAL")
        self._connection_lock = threading.Lock()
        self._shared: sqlite3.Connection | None = None

    @contextmanager
    def session(self):
        """Reuse one connection for the app lifetime, never across simultaneous operations."""
        with self._new_connection() as connection:
            self._shared = connection
            try:
                yield
            finally:
                with self._connection_lock:
                    self._shared = None

    @contextmanager
    def _connection(self):
        with self._connection_lock:
            if self._shared is not None:
                yield self._shared
                return
        with self._new_connection() as connection:
            yield connection

    @contextmanager
    def _new_connection(self):
        connection = sqlite3.connect(
            self.database_path, timeout=5, isolation_level=None, check_same_thread=False,
        )
        try:
            connection.row_factory = sqlite3.Row
            sync_mode = "FULL" if self.journal_mode == "DELETE" else "NORMAL"
            connection.execute(f"PRAGMA synchronous={sync_mode}")
            yield connection
        finally:
            connection.close()

    @contextmanager
    def _transaction(self, connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield
            connection.commit()
        except BaseException:
            connection.rollback()
            raise

    def initialize(self) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            mode = connection.execute(f"PRAGMA journal_mode={self.journal_mode}").fetchone()[0]
            if mode.upper() != self.journal_mode:
                raise sqlite3.OperationalError(f"Could not enable {self.journal_mode} journal")
            with self._transaction(connection):
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS stock (
                        event_id INTEGER PRIMARY KEY NOT NULL,
                        total_tickets INTEGER NOT NULL CHECK (total_tickets >= 0),
                        available_tickets INTEGER NOT NULL,
                        CHECK (available_tickets BETWEEN 0 AND total_tickets)
                    )
                """)
                # event_id and quantity are null when an unknown order_id is released.
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS reservations (
                        order_id TEXT PRIMARY KEY NOT NULL,
                        event_id INTEGER,
                        quantity INTEGER,
                        status TEXT NOT NULL CHECK (status IN ('RESERVED', 'RELEASED'))
                    )
                """)

    def has_stock(self) -> bool:
        with self._connection() as connection:
            return connection.execute("SELECT 1 FROM stock LIMIT 1").fetchone() is not None

    def add_missing_stock(self, events: list[StockSet]) -> None:
        with self._connection() as connection, self._transaction(connection):
            connection.executemany("""
                INSERT INTO stock (event_id, total_tickets, available_tickets)
                VALUES (?, ?, ?)
                ON CONFLICT (event_id) DO NOTHING
            """, [(e.event_id, e.total_tickets, e.total_tickets) for e in events])

    def set_stock(self, event_id: int, total_tickets: int) -> Stock:
        with self._connection() as connection:
            with self._transaction(connection):
                updated = connection.execute("""
                    INSERT INTO stock (event_id, total_tickets, available_tickets)
                    VALUES (?, ?, ?)
                    ON CONFLICT (event_id) DO UPDATE SET
                        total_tickets = excluded.total_tickets,
                        available_tickets = excluded.available_tickets
                    WHERE stock.available_tickets = stock.total_tickets
                """, (event_id, total_tickets, total_tickets)).rowcount
                if updated == 0:
                    raise StockInUse
        return Stock(event_id=event_id, total_tickets=total_tickets, available_tickets=total_tickets)

    def get_stock(self, event_id: int) -> Stock | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT event_id, total_tickets, available_tickets FROM stock WHERE event_id = ?",
                (event_id,),
            ).fetchone()
        return Stock.model_validate(dict(row)) if row else None

    def list_stock(self) -> list[Stock]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT event_id, total_tickets, available_tickets FROM stock",
            ).fetchall()
        return [Stock.model_validate(dict(row)) for row in rows]

    def reserve(self, request: ReserveRequest) -> Reservation:
        order_id = str(request.order_id)
        reservation = Reservation(**request.model_dump(), status="RESERVED")
        with self._connection() as connection:
            # BEGIN IMMEDIATE: one writer at a time, also across processes.
            with self._transaction(connection):
                row = connection.execute(
                    "SELECT event_id, quantity, status FROM reservations WHERE order_id = ?",
                    (order_id,),
                ).fetchone()
                if row is not None:
                    if row["status"] == "RELEASED":
                        raise ReservationRefused("ORDER_RELEASED", "order_id was already released")
                    if (row["event_id"], row["quantity"]) != (request.event_id, request.quantity):
                        raise ReservationRefused(
                            "ORDER_ID_CONFLICT", "order_id already used with different data",
                        )
                    return reservation
                updated = connection.execute("""
                    UPDATE stock SET available_tickets = available_tickets - ?
                    WHERE event_id = ? AND available_tickets >= ?
                """, (request.quantity, request.event_id, request.quantity)).rowcount
                if updated == 0:
                    exists = connection.execute(
                        "SELECT 1 FROM stock WHERE event_id = ?", (request.event_id,),
                    ).fetchone()
                    if exists is None:
                        raise ReservationRefused(
                            "EVENT_NOT_FOUND", "No stock configured for this event_id",
                        )
                    raise ReservationRefused("INSUFFICIENT_STOCK", "Not enough tickets available")
                connection.execute("""
                    INSERT INTO reservations (order_id, event_id, quantity, status)
                    VALUES (?, ?, ?, 'RESERVED')
                """, (order_id, request.event_id, request.quantity))
        return reservation

    def release(self, order_id: UUID) -> Release:
        key = str(order_id)
        with self._connection() as connection:
            with self._transaction(connection):
                row = connection.execute(
                    "SELECT event_id, quantity, status FROM reservations WHERE order_id = ?",
                    (key,),
                ).fetchone()
                if row is None:
                    # Recorded so that a late reserve is refused.
                    connection.execute(
                        "INSERT INTO reservations (order_id, status) VALUES (?, 'RELEASED')",
                        (key,),
                    )
                elif row["status"] == "RESERVED":
                    connection.execute("""
                        UPDATE stock SET available_tickets = available_tickets + ?
                        WHERE event_id = ?
                    """, (row["quantity"], row["event_id"]))
                    connection.execute(
                        "UPDATE reservations SET status = 'RELEASED' WHERE order_id = ?", (key,),
                    )
        return Release(order_id=order_id, status="RELEASED")
