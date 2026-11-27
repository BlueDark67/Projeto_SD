
import asyncio
import unittest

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


if __name__ == "__main__":
    unittest.main()
