import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from uuid import UUID


@dataclass
class _Entry:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    references: int = 0


class OrderLocks:
    """Per-order coordination owned by one service on one event loop."""

    def __init__(self):
        self._entries: dict[UUID, _Entry] = {}

    def is_held(self, order_id: UUID) -> bool:
        """True while a request holds or waits for this order's lock."""
        return order_id in self._entries

    @asynccontextmanager
    async def hold(self, order_id: UUID):
        # Registry changes contain no await and are atomic on this event loop.
        entry = self._entries.setdefault(order_id, _Entry())
        entry.references += 1
        acquired = False
        try:
            await entry.lock.acquire()
            acquired = True
            yield
        finally:
            if acquired:
                entry.lock.release()
            entry.references -= 1
            if entry.references == 0:
                del self._entries[order_id]
