import sqlite3
from contextlib import contextmanager
from pathlib import Path

from model.inventory import Stock


class InventoryRepository:
    def __init__(self, database_path: str | Path):
        if not str(database_path).strip() or str(database_path) == ":memory:":
            raise ValueError("Inventory requires a persistent database file path")
        self.database_path = Path(database_path)

    @contextmanager
    def _connection(self):
        connection = sqlite3.connect(self.database_path, timeout=5, isolation_level=None)
        try:
            connection.row_factory = sqlite3.Row
            # WAL + NORMAL: um crash do SO pode perder as ultimas transacoes.
            connection.execute("PRAGMA synchronous=NORMAL")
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
            mode = connection.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if mode.lower() != "wal":
                raise sqlite3.OperationalError("Could not enable WAL for Inventory")
            with self._transaction(connection):
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS stock (
                        event_id INTEGER PRIMARY KEY NOT NULL,
                        total_tickets INTEGER NOT NULL CHECK (total_tickets >= 0),
                        available_tickets INTEGER NOT NULL,
                        CHECK (available_tickets BETWEEN 0 AND total_tickets)
                    )
                """)
                # event_id e quantity sao nulos no release de um order_id desconhecido.
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS reservations (
                        order_id TEXT PRIMARY KEY NOT NULL,
                        event_id INTEGER,
                        quantity INTEGER,
                        status TEXT NOT NULL CHECK (status IN ('RESERVED', 'RELEASED'))
                    )
                """)

    def set_stock(self, event_id: int, total_tickets: int) -> Stock:
        with self._connection() as connection:
            with self._transaction(connection):
                connection.execute("""
                    INSERT INTO stock (event_id, total_tickets, available_tickets)
                    VALUES (?, ?, ?)
                    ON CONFLICT (event_id) DO UPDATE SET
                        total_tickets = excluded.total_tickets,
                        available_tickets = excluded.available_tickets
                """, (event_id, total_tickets, total_tickets))
                connection.execute("DELETE FROM reservations WHERE event_id = ?", (event_id,))
        return Stock(event_id=event_id, total_tickets=total_tickets, available_tickets=total_tickets)

    def get_stock(self, event_id: int) -> Stock | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT event_id, total_tickets, available_tickets FROM stock WHERE event_id = ?",
                (event_id,),
            ).fetchone()
        return Stock.model_validate(dict(row)) if row else None
