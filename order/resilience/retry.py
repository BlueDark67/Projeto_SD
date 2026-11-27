import asyncio
import random

from typing import Awaitable, Callable, TypeVar

from resilience.circuit_breaker import (
    CircuitBreaker,
    CircuitOpenError,
    CircuitState,
)


T = TypeVar("T")


async def retry_with_jitter(
    operation: Callable[[], Awaitable[T]],
    breaker: CircuitBreaker,
    should_retry: Callable[[Exception], bool],
    max_attempts: int = 3,
    base_delay: float = 0.2,
    max_delay: float = 2.0,
) -> T:

    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")

    if base_delay < 0 or max_delay < 0:
        raise ValueError("Retry delays cannot be negative")

    for attempt in range(max_attempts):
        try:
            return await breaker.execute(operation)

        except CircuitOpenError:
            raise

        except Exception as error:

            if breaker.state == CircuitState.OPEN:
                raise CircuitOpenError(
                    "Payment system unavailable, try again later"
                ) from error

            if not should_retry(error):
                raise

            if attempt == max_attempts - 1:
                raise

            delay_limit = min(
                max_delay,
                base_delay * (2 ** attempt),
            )

            delay = random.uniform(0, delay_limit)

            await asyncio.sleep(delay)

    raise RuntimeError("Unexpected retry state")