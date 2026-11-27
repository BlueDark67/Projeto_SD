
import asyncio
import os
import time

from enum import IntEnum
from typing import Awaitable, Callable, TypeVar

from monitoring.metrics import (
    circuit_breaker_state,
    circuit_breaker_fallbacks_total,
)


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
        latency_threshold: float = 5.0,
    ):
        if failure_threshold < 1:
            raise ValueError(
                "failure_threshold must be positive"
            )

        if recovery_timeout <= 0:
            raise ValueError(
                "recovery_timeout must be positive"
            )

        if latency_threshold <= 0:
            raise ValueError(
                "latency_threshold must be positive"
            )

        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.latency_threshold = latency_threshold

        self.state = CircuitState.CLOSED
        self.failure_count = 0
        self.opened_at = 0.0

        self.half_open_in_flight = False
        self.lock = asyncio.Lock()

        circuit_breaker_state.set(
            CircuitState.CLOSED.value
        )

    def _set_state(
        self,
        new_state: CircuitState,
    ) -> None:

        self.state = new_state

        circuit_breaker_state.set(
            new_state.value
        )

    def _open(self) -> None:

        self._set_state(
            CircuitState.OPEN
        )

        self.opened_at = time.monotonic()
        self.failure_count = 0
        self.half_open_in_flight = False

    def _close(self) -> None:

        self._set_state(
            CircuitState.CLOSED
        )

        self.failure_count = 0
        self.half_open_in_flight = False

    def _half_open(self) -> None:

        self._set_state(
            CircuitState.HALF_OPEN
        )

        self.half_open_in_flight = False

    def _reject_request(self) -> None:

        circuit_breaker_fallbacks_total.inc()

        raise CircuitOpenError(
            "Payment system unavailable, try again later"
        )

    async def execute(
        self,
        operation: Callable[[], Awaitable[T]],
    ) -> T:

        async with self.lock:

            now = time.monotonic()

            if self.state == CircuitState.OPEN:

                elapsed = now - self.opened_at

                if elapsed < self.recovery_timeout:
                    self._reject_request()

                self._half_open()

            if self.state == CircuitState.HALF_OPEN:

                if self.half_open_in_flight:
                    self._reject_request()

                self.half_open_in_flight = True

            started_state = self.state

        started_at = time.monotonic()

        try:

            result = await operation()

            elapsed = (
                time.monotonic() - started_at
            )

        except BaseException:

            async with self.lock:

                if started_state == CircuitState.HALF_OPEN:

                    self._open()

                elif self.state == CircuitState.CLOSED:

                    self.failure_count += 1

                    if (
                        self.failure_count
                        >= self.failure_threshold
                    ):
                        self._open()

            raise

        else:

            async with self.lock:

                slow_response = (
                    elapsed > self.latency_threshold
                )

                if started_state == CircuitState.HALF_OPEN:

                    if slow_response:
                        self._open()

                    else:
                        self._close()

                elif self.state == CircuitState.CLOSED:

                    if slow_response:

                        self.failure_count += 1

                        if (
                            self.failure_count
                            >= self.failure_threshold
                        ):
                            self._open()

                    else:
                        self.failure_count = 0

            return result


circuit_breaker = CircuitBreaker(
    failure_threshold=int(
        os.getenv(
            "CB_FAILURE_THRESHOLD",
            "3"
        )
    ),
    recovery_timeout=float(
        os.getenv(
            "CB_RECOVERY_TIMEOUT",
            "15"
        )
    ),
    latency_threshold=float(
        os.getenv(
            "CB_LATENCY_THRESHOLD",
            "5"
        )
    ),
)
