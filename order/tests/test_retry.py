
import unittest

from resilience.circuit_breaker import (
    CircuitBreaker,
    CircuitOpenError,
    CircuitState,
)

from resilience.retry import retry_with_jitter


class RetryTests(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.breaker = CircuitBreaker(
            failure_threshold=3,
            recovery_timeout=15,
            latency_threshold=5,
        )

    async def test_success_without_retry(self):
        calls = 0

        async def operation():
            nonlocal calls
            calls += 1
            return "SUCCESS"

        result = await retry_with_jitter(
            operation,
            self.breaker,
            should_retry=lambda error: True,
            base_delay=0,
        )

        self.assertEqual(result, "SUCCESS")
        self.assertEqual(calls, 1)

    async def test_retry_after_temporary_failure(self):
        calls = 0

        async def operation():
            nonlocal calls
            calls += 1

            if calls == 1:
                raise ConnectionError("Temporary failure")

            return "SUCCESS"

        result = await retry_with_jitter(
            operation,
            self.breaker,
            should_retry=lambda error: isinstance(
                error, ConnectionError
            ),
            base_delay=0,
        )

        self.assertEqual(result, "SUCCESS")
        self.assertEqual(calls, 2)

    async def test_non_retryable_error(self):
        calls = 0

        async def operation():
            nonlocal calls
            calls += 1
            raise ValueError("Invalid payment")

        with self.assertRaises(ValueError):
            await retry_with_jitter(
                operation,
                self.breaker,
                should_retry=lambda error: isinstance(
                    error, ConnectionError
                ),
                base_delay=0,
            )

        self.assertEqual(calls, 1)

    async def test_circuit_open_stops_retries(self):
        breaker = CircuitBreaker(
            failure_threshold=2,
            recovery_timeout=15,
            latency_threshold=5,
        )

        calls = 0

        async def operation():
            nonlocal calls
            calls += 1
            raise ConnectionError("Payment unavailable")

        # As duas primeiras tentativas chegam a operacao.
        # Depois da segunda falha, o circuito abre.
        # O Retry preserva a excecao original.
        with self.assertRaises(ConnectionError):
            await retry_with_jitter(
                operation,
                breaker,
                should_retry=lambda error: True,
                max_attempts=5,
                base_delay=0,
            )

        self.assertEqual(calls, 2)
        self.assertEqual(
            breaker.state,
            CircuitState.OPEN,
        )

        # O circuito aberto rejeita imediatamente
        # novos pedidos, sem executar a operacao.
        with self.assertRaises(CircuitOpenError):
            await retry_with_jitter(
                operation,
                breaker,
                should_retry=lambda error: True,
                max_attempts=5,
                base_delay=0,
            )

        self.assertEqual(calls, 2)

    async def test_open_circuit_makes_no_calls(self):
        breaker = CircuitBreaker(
            failure_threshold=1,
            recovery_timeout=15,
            latency_threshold=5,
        )

        async def fail():
            raise ConnectionError("Payment unavailable")

        with self.assertRaises(ConnectionError):
            await breaker.execute(fail)

        calls = 0

        async def operation():
            nonlocal calls
            calls += 1
            return "SUCCESS"

        with self.assertRaises(CircuitOpenError):
            await retry_with_jitter(
                operation,
                breaker,
                should_retry=lambda error: True,
                base_delay=0,
            )

        self.assertEqual(calls, 0)


if __name__ == "__main__":
    unittest.main()
