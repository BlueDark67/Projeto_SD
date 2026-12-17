
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from resilience.circuit_breaker import (
    CircuitBreaker,
    CircuitOpenError,
    CircuitState,
)


class CircuitBreakerTests(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.breaker = CircuitBreaker(
            failure_threshold=3,
            recovery_timeout=0.02,
            latency_threshold=1.0,
        )

    async def successful_payment(self):
        return {"status": "SUCCESS"}

    async def failed_payment(self):
        raise ConnectionError("Payment unavailable")

    async def test_initial_state(self):
        self.assertEqual(
            self.breaker.state,
            CircuitState.CLOSED,
        )

    async def test_opens_after_three_failures(self):
        for _ in range(3):
            with self.assertRaises(ConnectionError):
                await self.breaker.execute(
                    self.failed_payment
                )

        self.assertEqual(
            self.breaker.state,
            CircuitState.OPEN,
        )

    async def test_open_blocks_payment_calls(self):
        for _ in range(3):
            with self.assertRaises(ConnectionError):
                await self.breaker.execute(
                    self.failed_payment
                )

        calls = 0

        async def payment():
            nonlocal calls
            calls += 1
            return {"status": "SUCCESS"}

        with self.assertRaises(CircuitOpenError):
            await self.breaker.execute(payment)

        self.assertEqual(calls, 0)

    async def test_half_open_recovers(self):
        for _ in range(3):
            with self.assertRaises(ConnectionError):
                await self.breaker.execute(
                    self.failed_payment
                )

        await asyncio.sleep(0.03)

        # A verificacao antes da reserva nao pode consumir a sonda de recuperacao.
        self.breaker.reject_if_open()
        self.assertEqual(self.breaker.state, CircuitState.OPEN)

        result = await self.breaker.execute(
            self.successful_payment
        )

        self.assertEqual(
            result["status"],
            "SUCCESS",
        )

        self.assertEqual(
            self.breaker.state,
            CircuitState.CLOSED,
        )

    async def test_half_open_failure_reopens(self):
        for _ in range(3):
            with self.assertRaises(ConnectionError):
                await self.breaker.execute(
                    self.failed_payment
                )

        await asyncio.sleep(0.03)

        with self.assertRaises(ConnectionError):
            await self.breaker.execute(
                self.failed_payment
            )

        self.assertEqual(
            self.breaker.state,
            CircuitState.OPEN,
        )

    async def test_slow_success_preserves_payment_result(self):
        breaker = CircuitBreaker(
            failure_threshold=1,
            recovery_timeout=15,
            latency_threshold=0.01,
        )

        async def slow_payment():
            await asyncio.sleep(0.03)
            return {"status": "SUCCESS"}

        result = await breaker.execute(
            slow_payment
        )

        self.assertEqual(
            result["status"],
            "SUCCESS",
        )

        self.assertEqual(
            breaker.state,
            CircuitState.OPEN,
        )


class OpenReasonLoggingTests(unittest.IsolatedAsyncioTestCase):
    """Cada abertura do circuito regista o motivo, para diagnosticar rajadas."""

    async def test_logs_exception_type_when_failures_open_the_circuit(self):
        breaker = CircuitBreaker(failure_threshold=1)

        async def failing():
            raise ConnectionError("Payment unavailable")

        with self.assertLogs("resilience.circuit_breaker", "WARNING") as logs:
            with self.assertRaises(ConnectionError):
                await breaker.execute(failing)

        self.assertIn("opened", logs.output[0])
        self.assertIn("ConnectionError", logs.output[0])

    async def test_logs_duration_when_a_slow_response_opens_the_circuit(self):
        now = [0.0]
        breaker = CircuitBreaker(failure_threshold=1, latency_threshold=1.0)

        async def slow():
            now[0] += 2.5
            return "ok"

        with patch("resilience.circuit_breaker.time", SimpleNamespace(monotonic=lambda: now[0])):
            with self.assertLogs("resilience.circuit_breaker", "WARNING") as logs:
                await breaker.execute(slow)

        opened = [line for line in logs.output if "opened" in line]
        self.assertEqual(len(opened), 1)
        self.assertIn("slow response 2.50s", opened[0])

    async def test_logs_slow_call_that_does_not_open_the_circuit(self):
        now = [0.0]
        breaker = CircuitBreaker(failure_threshold=3, latency_threshold=1.0)

        async def slow():
            now[0] += 0.6  # acima de metade do limite, abaixo do limite
            return "ok"

        async def fast():
            now[0] += 0.01
            return "ok"

        with patch("resilience.circuit_breaker.time", SimpleNamespace(monotonic=lambda: now[0])):
            with self.assertLogs("resilience.circuit_breaker", "WARNING") as logs:
                await breaker.execute(fast)
                await breaker.execute(slow)

        self.assertEqual(len(logs.output), 1)
        self.assertIn("slow call 0.60s", logs.output[0])
        self.assertEqual(breaker.state, CircuitState.CLOSED)


class ConcurrencyCapTests(unittest.IsolatedAsyncioTestCase):
    """O limite de chamadas em simultaneo nao conta a espera como latencia."""

    async def test_shared_payment_breaker_caps_calls_by_default(self):
        from resilience.circuit_breaker import circuit_breaker

        self.assertIsNotNone(circuit_breaker._slots)
        self.assertEqual(circuit_breaker._slots._value, 8)

    async def test_rejects_invalid_max_concurrency(self):
        with self.assertRaises(ValueError):
            CircuitBreaker(max_concurrency=0)

    async def test_never_exceeds_max_concurrency(self):
        breaker = CircuitBreaker(max_concurrency=3, latency_threshold=60.0)
        release = asyncio.Event()
        in_flight = 0
        peak = 0

        async def operation():
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            await release.wait()
            in_flight -= 1
            return "ok"

        tasks = [asyncio.create_task(breaker.execute(operation)) for _ in range(10)]
        for _ in range(20):
            await asyncio.sleep(0)

        self.assertEqual(in_flight, 3)
        release.set()
        self.assertEqual(await asyncio.gather(*tasks), ["ok"] * 10)
        self.assertEqual(peak, 3)
        self.assertEqual(breaker.state, CircuitState.CLOSED)

    async def test_queue_wait_is_not_counted_as_slow_response(self):
        now = [0.0]
        fake_time = SimpleNamespace(monotonic=lambda: now[0])
        breaker = CircuitBreaker(
            failure_threshold=1, max_concurrency=1, latency_threshold=0.15,
        )
        first_started = asyncio.Event()
        release_first = asyncio.Event()

        async def first():
            first_started.set()
            await release_first.wait()
            now[0] += 0.1
            return "first"

        async def second():
            now[0] += 0.1
            return "second"

        with patch("resilience.circuit_breaker.time", fake_time):
            first_task = asyncio.create_task(breaker.execute(first))
            await first_started.wait()
            second_task = asyncio.create_task(breaker.execute(second))
            for _ in range(5):
                await asyncio.sleep(0)
            release_first.set()
            results = await asyncio.gather(first_task, second_task)

        # A segunda chamada esteve 0,2 s desde a chegada, mas só 0,1 s no Payment.
        self.assertEqual(results, ["first", "second"])
        self.assertEqual(breaker.state, CircuitState.CLOSED)
        self.assertEqual(breaker.failure_count, 0)

    async def test_call_queued_while_circuit_opens_is_rejected(self):
        breaker = CircuitBreaker(failure_threshold=1, max_concurrency=1)
        first_started = asyncio.Event()
        release_first = asyncio.Event()
        second_calls = 0

        async def first():
            first_started.set()
            await release_first.wait()
            raise ConnectionError("Payment unavailable")

        async def second():
            nonlocal second_calls
            second_calls += 1
            return "should not run"

        first_task = asyncio.create_task(breaker.execute(first))
        await first_started.wait()
        second_task = asyncio.create_task(breaker.execute(second))
        for _ in range(5):
            await asyncio.sleep(0)
        release_first.set()

        with self.assertRaises(ConnectionError):
            await first_task
        with self.assertRaises(CircuitOpenError):
            await second_task

        self.assertEqual(second_calls, 0)
        self.assertEqual(breaker.state, CircuitState.OPEN)

    async def test_slot_is_released_after_failure(self):
        breaker = CircuitBreaker(failure_threshold=5, max_concurrency=1)

        async def failing():
            raise ConnectionError("Payment unavailable")

        async def succeeding():
            return "ok"

        with self.assertRaises(ConnectionError):
            await breaker.execute(failing)

        self.assertEqual(await asyncio.wait_for(breaker.execute(succeeding), 1), "ok")


if __name__ == "__main__":
    unittest.main()
