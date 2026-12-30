import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from model.payment import Payment


class PaymentAmountConflict(Exception):
    pass


class PaymentCancelled(Exception):
    pass


class PaymentsRepository:
    def __init__(self, database_path: str | Path):
        if not str(database_path).strip() or str(database_path) == ":memory:":
            raise ValueError("Payment requires a persistent database file path")
        self.database_path = Path(database_path)
        self.journal_mode = os.getenv("SQLITE_JOURNAL_MODE", "WAL").upper()
        if self.journal_mode not in {"DELETE", "WAL"}:
            raise ValueError("SQLITE_JOURNAL_MODE must be DELETE or WAL")
        # Writers of this process queue here instead of spinning in SQLite's busy
        # handler, whose unfair back-off gave multi-second waits under 20 writers.
        self._write_lock = threading.Lock()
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
        # Release before a simulated delay or any other await in the service.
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
            connection.execute("PRAGMA foreign_keys=ON")
            sync_mode = "FULL" if self.journal_mode == "DELETE" else "NORMAL"
            connection.execute(f"PRAGMA synchronous={sync_mode}")
            yield connection
        finally:
            connection.close()

    @contextmanager
    def _transaction(self, connection):
        with self._write_lock:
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
                # A cancellation may arrive before the first payment request.
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS payment_cancellations (
                        order_id TEXT PRIMARY KEY NOT NULL
                    )
                """)
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS payment_orders (
                        order_id TEXT PRIMARY KEY NOT NULL,
                        amount TEXT NOT NULL
                    )
                """)
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS payment_attempts (
                        id TEXT PRIMARY KEY NOT NULL,
                        order_id TEXT NOT NULL REFERENCES payment_orders(order_id),
                        status TEXT NOT NULL CHECK (status IN ('SUCCESS', 'FAILED')),
                        processed_at TEXT NOT NULL
                    )
                """)
                connection.execute("""
                    CREATE UNIQUE INDEX IF NOT EXISTS payment_one_success_per_order
                    ON payment_attempts(order_id) WHERE status = 'SUCCESS'
                """)
                connection.execute("""
                    CREATE INDEX IF NOT EXISTS payment_attempts_by_order
                    ON payment_attempts(order_id)
                """)

    def cancel_if_unpaid(self, order_id: UUID) -> Payment | None:
        # BEGIN IMMEDIATE serializes this decision with save_attempt.
        with self._connection() as connection, self._transaction(connection):
            success = self._get_success(connection, order_id)
            if success is None:
                connection.execute(
                    "INSERT OR IGNORE INTO payment_cancellations VALUES (?)",
                    (str(order_id),),
                )
            return success

    @staticmethod
    def _check_active(connection, order_id: UUID) -> None:
        if connection.execute(
            "SELECT 1 FROM payment_cancellations WHERE order_id = ?", (str(order_id),)
        ).fetchone():
            raise PaymentCancelled

    def associate_order(self, order_id: UUID, amount: str) -> None:
        with self._connection() as connection:
            with self._transaction(connection):
                self._check_active(connection, order_id)
                row = connection.execute(
                    "SELECT amount FROM payment_orders WHERE order_id = ?",
                    (str(order_id),),
                ).fetchone()
                if row is None:
                    connection.execute(
                        "INSERT INTO payment_orders (order_id, amount) VALUES (?, ?)",
                        (str(order_id), amount),
                    )
                elif row["amount"] != amount:
                    raise PaymentAmountConflict

    def get_success(self, order_id: UUID) -> Payment | None:
        with self._connection() as connection:
            return self._get_success(connection, order_id)

    @staticmethod
    def _get_success(connection, order_id: UUID) -> Payment | None:
        row = connection.execute("""
            SELECT a.id, a.order_id, o.amount, a.status, a.processed_at
            FROM payment_attempts a
            JOIN payment_orders o ON o.order_id = a.order_id
            WHERE a.order_id = ? AND a.status = 'SUCCESS'
        """, (str(order_id),)).fetchone()
        return Payment.model_validate(dict(row)) if row else None

    def get_latest_attempt(self, order_id: UUID) -> Payment | None:
        with self._connection() as connection:
            row = connection.execute("""
                SELECT a.id, a.order_id, o.amount, a.status, a.processed_at
                FROM payment_attempts a
                JOIN payment_orders o ON o.order_id = a.order_id
                WHERE a.order_id = ?
                ORDER BY a.processed_at DESC
                LIMIT 1
            """, (str(order_id),)).fetchone()
        return Payment.model_validate(dict(row)) if row else None

    def save_attempt(self, payment: Payment) -> None:
        with self._connection() as connection:
            with self._transaction(connection):
                # A cancellation can commit during the simulated payment delay.
                self._check_active(connection, payment.order_id)
                row = connection.execute(
                    "SELECT amount FROM payment_orders WHERE order_id = ?",
                    (str(payment.order_id),),
                ).fetchone()
                if row is not None and row["amount"] != payment.amount:
                    raise PaymentAmountConflict
                connection.execute("""
                    INSERT INTO payment_attempts (id, order_id, status, processed_at)
                    VALUES (?, ?, ?, ?)
                """, (
                    str(payment.id), str(payment.order_id), payment.status.value,
                    payment.model_dump(mode="json")["processed_at"],
                ))
