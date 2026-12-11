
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
    """
    Executa uma operacao com Circuit Breaker
    e exponential backoff com jitter.

    Regras:
      - Circuito OPEN antes da primeira tentativa:
        propaga CircuitOpenError.

      - Erro depois de uma tentativa executada:
        preserva a excecao original.

      - Circuito abre durante as tentativas:
        nao esconde o erro anterior.

      - Nunca faz retries quando o circuito
        estiver OPEN.
    """

    if max_attempts < 1:
        raise ValueError(
            "max_attempts must be at least 1"
        )

    if base_delay < 0 or max_delay < 0:
        raise ValueError(
            "Retry delays cannot be negative"
        )

    last_retryable_error: Exception | None = None

    for attempt in range(max_attempts):
        try:
            return await breaker.execute(operation)

        except CircuitOpenError:
            # Se ja existiu uma tentativa falhada
            # nesta chamada, preservar o seu erro.
            # Pode tratar-se de um pagamento realizado
            # cuja resposta nunca chegou ao Order.
            if last_retryable_error is not None:
                raise last_retryable_error

            # Circuito rejeitou antes de qualquer
            # tentativa desta chamada.
            raise

        except Exception as error:
            retryable = should_retry(error)

            if not retryable:
                raise

            last_retryable_error = error

            # O circuito pode ter aberto devido
            # a esta tentativa. Nao converter
            # o erro original em CircuitOpenError.
            if breaker.state == CircuitState.OPEN:
                raise

            if attempt == max_attempts - 1:
                raise

            delay_limit = min(
                max_delay,
                base_delay * (2 ** attempt),
            )

            delay = random.uniform(
                0,
                delay_limit,
            )

            await asyncio.sleep(delay)

    raise RuntimeError(
        "Unexpected retry state"
    )
