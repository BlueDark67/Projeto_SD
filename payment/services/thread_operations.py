import asyncio
import logging
from collections.abc import Callable
from typing import ParamSpec, TypeVar


logger = logging.getLogger(__name__)
P = ParamSpec("P")
T = TypeVar("T")


async def complete_thread_operation(operation: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Defer caller cancellation until an already scheduled operation finishes."""
    task = asyncio.create_task(asyncio.to_thread(operation, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Repeated cancellations must not release the caller's order lock while
        # this thread may still be committing. Keep a strong reference to task.
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        try:
            task.result()
        except Exception:
            logger.exception("Storage operation failed while caller was cancelled")
        raise
