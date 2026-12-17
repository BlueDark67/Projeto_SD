
import asyncio
import logging
import os
import time

from enum import IntEnum
from typing import Awaitable, Callable, TypeVar

from monitoring.metrics import (
    circuit_breaker_state,
    circuit_breaker_fallbacks_total,
)


T = TypeVar("T")

logger = logging.getLogger(__name__)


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
        max_concurrency: int | None = None,
    ):
        if max_concurrency is not None and max_concurrency < 1:
            raise ValueError(
                "max_concurrency must be positive"
            )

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

        # Limita as chamadas em simultaneo ao servico protegido. A espera por
        # uma vaga nao conta como latencia: so o tempo da chamada e medido.
        self._slots = (
            asyncio.Semaphore(max_concurrency)
            if max_concurrency is not None
            else None
        )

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

    def _open(self, reason: str) -> None:

        logger.warning(
            "Circuit breaker opened: %s (failure_count=%s)",
            reason,
            self.failure_count,
        )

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

    def reject_if_open(self) -> None:
        """Falha sem ocupar a sonda. Apenas execute pode iniciar a recuperacao."""
        if self.state == CircuitState.OPEN:
            if time.monotonic() - self.opened_at < self.recovery_timeout:
                self._reject_request()
        elif self.state == CircuitState.HALF_OPEN and self.half_open_in_flight:
            self._reject_request()

    async def execute(
        self,
        operation: Callable[[], Awaitable[T]],
    ) -> T:

        async with self.lock:

            self.reject_if_open()

            if self.state == CircuitState.OPEN:
                self._half_open()

            if self.state == CircuitState.HALF_OPEN:
                self.half_open_in_flight = True

            started_state = self.state

        # Em HALF_OPEN so passa uma sonda; nao ha fila.
        if self._slots is None or started_state != CircuitState.CLOSED:
            return await self._call(operation, started_state)

        async with self._slots:
            # O circuito pode ter aberto enquanto esta chamada esperava a vaga:
            # falhar depressa em vez de chamar um servico que ja se sabe em falha.
            if self.state != CircuitState.CLOSED:
                self._reject_request()

            return await self._call(operation, started_state)

    async def _call(
        self,
        operation: Callable[[], Awaitable[T]],
        started_state: CircuitState,
    ) -> T:

        started_at = time.monotonic()

        try:

            result = await operation()

            elapsed = (
                time.monotonic() - started_at
            )

        except BaseException as error:

            reason = f"{type(error).__name__} after {time.monotonic() - started_at:.2f}s"

            async with self.lock:

                if started_state == CircuitState.HALF_OPEN:

                    self._open(f"half-open probe failed: {reason}")

                elif self.state == CircuitState.CLOSED:

                    self.failure_count += 1

                    if (
                        self.failure_count
                        >= self.failure_threshold
                    ):
                        self._open(reason)

            raise

        else:

            async with self.lock:

                slow_response = (
                    elapsed > self.latency_threshold
                )
                slow_reason = (
                    f"slow response {elapsed:.2f}s "
                    f"(limit {self.latency_threshold:.2f}s)"
                )

                # Chamadas perto do limite ajudam a ver quando e porque o circuito abre.
                if elapsed > self.latency_threshold / 2:
                    logger.warning(
                        "Payment slow call %.2fs (limit %.2fs, state %s)",
                        elapsed,
                        self.latency_threshold,
                        self.state.name,
                    )

                if started_state == CircuitState.HALF_OPEN:

                    if slow_response:
                        self._open(f"half-open probe: {slow_reason}")

                    else:
                        self._close()

                elif self.state == CircuitState.CLOSED:

                    if slow_response:

                        self.failure_count += 1

                        if (
                            self.failure_count
                            >= self.failure_threshold
                        ):
                            self._open(slow_reason)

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
    # Evita que uma rajada enfileire todas as chamadas no Payment (uma
    # escrita SQLite de cada vez) e as faça parecer lentas ao circuito.
    max_concurrency=int(
        os.getenv(
            "PAYMENT_MAX_CONCURRENCY",
            "8"
        )
    ),
)
