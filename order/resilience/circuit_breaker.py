
import asyncio
import os
import time

from enum import IntEnum
from typing import Awaitable, Callable, TypeVar


T = TypeVar("T")


class CircuitState(IntEnum):
    CLOSED = 0
    OPEN = 1
    HALF_OPEN = 2


class CircuitOpenError(Exception):
    pass


class CircuitBreaker:

    def __init__(
        self,
        failure_threshold: int = 3,
        recovery_timeout: float = 15.0,
        latency_threshold: float = 5.0
    ):
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be positive")

        if recovery_timeout <= 0 or latency_threshold <= 0:
            raise ValueError("Timeouts must be positive")

        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.latency_threshold = latency_threshold

        self.state = CircuitState.CLOSED
        self.failure_count = 0
        self.opened_at = 0.0

        self.half_open_in_flight = False
        self.lock = asyncio.Lock()

    def _open(self):
        self.state = CircuitState.OPEN
        self.opened_at = time.monotonic()
        self.failure_count = 0
        self.half_open_in_flight = False

    async def execute(
        self,
        operation: Callable[[], Awaitable[T]]
    ) -> T:

        async with self.lock:
            now = time.monotonic()

            if self.state == CircuitState.OPEN:
                elapsed = now - self.opened_at

                if elapsed < self.recovery_timeout:
                    raise CircuitOpenError(
                        "Payment system unavailable, try again later"
                    )

                self.state = CircuitState.HALF_OPEN
                self.half_open_in_flight = False

            if self.state == CircuitState.HALF_OPEN:
                if self.half_open_in_flight:
                    raise CircuitOpenError(
                        "Payment system unavailable, try again later"
                    )

                self.half_open_in_flight = True

            started_state = self.state

        started_at = time.monotonic()

        try:
            result = await operation()

            elapsed = time.monotonic() - started_at

            if elapsed > self.latency_threshold:
                raise TimeoutError(
                    "Payment latency threshold exceeded"
                )

        except Exception:
            async with self.lock:
                if started_state == CircuitState.HALF_OPEN:
                    self._open()

                elif self.state == CircuitState.CLOSED:
                    self.failure_count += 1

                    if self.failure_count >= self.failure_threshold:
                        self._open()

            raise

        else:
            async with self.lock:
                if started_state == CircuitState.HALF_OPEN:
                    self.state = CircuitState.CLOSED
                    self.failure_count = 0
                    self.half_open_in_flight = False

                elif self.state == CircuitState.CLOSED:
                    self.failure_count = 0

            return result


circuit_breaker = CircuitBreaker(
    failure_threshold=int(
        os.getenv("CB_FAILURE_THRESHOLD", "3")
    ),
    recovery_timeout=float(
        os.getenv("CB_RECOVERY_TIMEOUT", "15")
    ),
    latency_threshold=float(
        os.getenv("CB_LATENCY_THRESHOLD", "5")
    )
)
