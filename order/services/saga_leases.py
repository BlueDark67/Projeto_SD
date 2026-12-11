import math
import time

from contextlib import closing
from uuid import UUID, uuid4

from storage import _connect


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _duration_ms(ttl_seconds: float) -> int:
    if not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
        raise ValueError("Lease TTL must be positive and finite")
    return max(1, math.ceil(ttl_seconds * 1000))


def acquire_saga_lease(order_id: UUID, ttl_seconds: float = 30.0) -> str | None:
    """Adquire um lease, ou devolve None se ja existir um lease valido."""
    now = _now_ms()
    expires_at = now + _duration_ms(ttl_seconds)
    token = str(uuid4())

    with closing(_connect()) as connection:
        with connection:
            cursor = connection.execute(
                """
                INSERT INTO saga_leases (order_id, owner_token, expires_at_ms)
                SELECT ?, ?, ?
                WHERE EXISTS (
                    SELECT 1 FROM saga_transactions WHERE order_id = ?
                )
                ON CONFLICT(order_id) DO UPDATE SET
                    owner_token = excluded.owner_token,
                    expires_at_ms = excluded.expires_at_ms
                WHERE saga_leases.expires_at_ms <= ?
                """,
                (str(order_id), token, expires_at, str(order_id), now),
            )
            if cursor.rowcount != 1:
                return None
    return token


def renew_saga_lease(
    order_id: UUID, owner_token: str, ttl_seconds: float = 30.0
) -> bool:
    """Renova apenas se o token corresponder a um lease ainda valido."""
    now = _now_ms()
    expires_at = now + _duration_ms(ttl_seconds)

    with closing(_connect()) as connection:
        with connection:
            cursor = connection.execute(
                """
                UPDATE saga_leases
                SET expires_at_ms = ?
                WHERE order_id = ?
                  AND owner_token = ?
                  AND expires_at_ms > ?
                """,
                (expires_at, str(order_id), owner_token, now),
            )
            return cursor.rowcount == 1


def release_saga_lease(order_id: UUID, owner_token: str) -> bool:
    """Liberta apenas o lease pertencente ao token indicado."""
    with closing(_connect()) as connection:
        with connection:
            cursor = connection.execute(
                """
                DELETE FROM saga_leases
                WHERE order_id = ? AND owner_token = ?
                """,
                (str(order_id), owner_token),
            )
            return cursor.rowcount == 1


# O token e local a cada task asyncio/contexto de execucao.
import asyncio
import logging
from contextlib import asynccontextmanager
from contextvars import ContextVar

logger = logging.getLogger(__name__)

_active_lease: ContextVar[tuple[str, str] | None] = ContextVar(
    "active_saga_lease", default=None
)


class SagaLeaseUnavailable(RuntimeError):
    """Outra execucao detem o controlo desta Saga."""


def current_saga_lease_token(order_id: UUID) -> str | None:
    active = _active_lease.get()
    if active is not None and active[0] == str(order_id):
        return active[1]
    return None


@asynccontextmanager
async def saga_lease(
    order_id: UUID,
    ttl_seconds: float = 30.0,
    renew_interval_seconds: float = 10.0,
):
    """Controlo exclusivo com renovacao durante chamadas externas.

    O proprietario tem de validar o token nas transicoes SQLite.
    Apos um timeout, nunca e seguro repetir pagamentos incertos.
    """
    if not 0 < renew_interval_seconds < ttl_seconds:
        raise ValueError("Renew interval must be between zero and TTL")

    token = acquire_saga_lease(order_id, ttl_seconds)
    if token is None:
        raise SagaLeaseUnavailable(f"Saga {order_id} already has an owner")

    context_token = _active_lease.set((str(order_id), token))
    lost = asyncio.Event()

    async def renew_forever():
        try:
            while True:
                await asyncio.sleep(renew_interval_seconds)
                try:
                    success = renew_saga_lease(order_id, token, ttl_seconds)
                except Exception:
                    logger.exception("Cannot renew Saga lease for %s", order_id)
                    success = False
                if not success:
                    lost.set()
                    logger.error("Saga lease lost for %s", order_id)
                    return
        except asyncio.CancelledError:
            raise

    task = asyncio.create_task(renew_forever(), name=f"saga_lease_{order_id}")
    try:
        yield token
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        try:
            release_saga_lease(order_id, token)
        finally:
            _active_lease.reset(context_token)
