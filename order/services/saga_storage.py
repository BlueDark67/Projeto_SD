from contextlib import closing
from datetime import datetime, timezone
from enum import Enum
import time
from uuid import UUID

from monitoring.metrics import (
    saga_duration_seconds,
    saga_transactions_initiated_total,
    saga_transactions_success_total,
    saga_transactions_aborted_total,
)
from models.order import OrderResponse, OrderStatus
from storage import _connect
from services.saga_leases import current_saga_lease_token


class SagaState(str, Enum):
    RESERVE_PENDING = "RESERVE_PENDING"
    RESERVATION_UNKNOWN = "RESERVATION_UNKNOWN"
    RESERVED = "RESERVED"
    PAYMENT_PENDING = "PAYMENT_PENDING"
    PAYMENT_UNKNOWN = "PAYMENT_UNKNOWN"
    COMPENSATION_PENDING = "COMPENSATION_PENDING"
    COMPLETED = "COMPLETED"
    ABORTED = "ABORTED"


ALLOWED_TRANSITIONS = {
    SagaState.RESERVE_PENDING: {
        SagaState.RESERVED,
        SagaState.RESERVATION_UNKNOWN,
        SagaState.ABORTED,
    },
    SagaState.RESERVATION_UNKNOWN: {
        SagaState.RESERVED,
        SagaState.COMPENSATION_PENDING,
        SagaState.ABORTED,
    },
    SagaState.RESERVED: {
        SagaState.PAYMENT_PENDING,
        SagaState.COMPENSATION_PENDING,
    },
    SagaState.PAYMENT_PENDING: {
        SagaState.PAYMENT_UNKNOWN,
        SagaState.COMPENSATION_PENDING,
        SagaState.COMPLETED,
    },
    SagaState.PAYMENT_UNKNOWN: {
        SagaState.COMPLETED,
        SagaState.COMPENSATION_PENDING,
    },
    SagaState.COMPENSATION_PENDING: {
        SagaState.ABORTED,
    },
    SagaState.COMPLETED: set(),
    SagaState.ABORTED: set(),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _observe_saga_duration(outcome: str, created_at: str, finished_at: str) -> None:
    elapsed = datetime.fromisoformat(finished_at) - datetime.fromisoformat(created_at)
    saga_duration_seconds.labels(outcome=outcome).observe(max(0.0, elapsed.total_seconds()))


def create_order_with_saga(
    order: OrderResponse,
) -> None:
    """
    Cria Order e Saga na mesma transacao SQLite.

    Order inicial: PENDING
    Saga inicial: RESERVE_PENDING

    Se a criacao da Saga falhar, a criacao
    da Order tambem e revertida.
    """

    if order.status != OrderStatus.PENDING:
        raise ValueError(
            "New order must have PENDING status"
        )

    now = _now()

    with closing(_connect()) as connection:
        with connection:
            connection.execute(
                """
                INSERT INTO orders (
                    order_id,
                    customer_id,
                    event_id,
                    quantity,
                    email,
                    created_at,
                    total_amount,
                    status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(order.order_id),
                    str(order.customer_id),
                    order.event_id,
                    order.quantity,
                    str(order.email),
                    order.created_at.isoformat(),
                    str(order.total_amount),
                    OrderStatus.PENDING.value,
                ),
            )

            connection.execute(
                """
                INSERT INTO saga_transactions (
                    order_id,
                    state,
                    last_error,
                    created_at,
                    updated_at
                )
                VALUES (?, ?, NULL, ?, ?)
                """,
                (
                    str(order.order_id),
                    SagaState.RESERVE_PENDING.value,
                    now,
                    now,
                ),
            )

    # Incrementar apenas depois da transacao.
    saga_transactions_initiated_total.inc()


def create_saga(order_id: UUID) -> dict:
    """
    Cria uma Saga para uma Order PENDING existente.

    Mantida por compatibilidade com os testes
    e com a logica ja implementada.

    Para novas encomendas, utilizar
    create_order_with_saga().
    """

    key = str(order_id)
    now = _now()

    with closing(_connect()) as connection:
        with connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO saga_transactions (
                    order_id,
                    state,
                    last_error,
                    created_at,
                    updated_at
                )
                SELECT order_id, ?, NULL, ?, ?
                FROM orders
                WHERE order_id = ?
                  AND status = ?
                """,
                (
                    SagaState.RESERVE_PENDING.value,
                    now,
                    now,
                    key,
                    OrderStatus.PENDING.value,
                ),
            )

            row = connection.execute(
                """
                SELECT *
                FROM saga_transactions
                WHERE order_id = ?
                """,
                (key,),
            ).fetchone()

            if row is None:
                raise ValueError(
                    "Order does not exist or is not PENDING"
                )

            return dict(row)


def get_saga(order_id: UUID) -> dict | None:
    """
    Consulta a Saga de uma encomenda.
    """

    with closing(_connect()) as connection:
        row = connection.execute(
            """
            SELECT *
            FROM saga_transactions
            WHERE order_id = ?
            """,
            (str(order_id),),
        ).fetchone()

    return dict(row) if row else None


def transition_saga(
    order_id: UUID,
    expected_state: SagaState,
    new_state: SagaState,
    last_error: str | None = None,
) -> dict:
    """
    Altera o estado da Saga apenas quando
    o estado atual corresponde ao esperado.

    Evita sobrescritas silenciosas entre
    operacoes concorrentes.
    """

    if new_state not in ALLOWED_TRANSITIONS[expected_state]:
        raise ValueError(
            f"Invalid saga transition: "
            f"{expected_state.value} -> {new_state.value}"
        )

    with closing(_connect()) as connection:
        with connection:
            cursor = connection.execute(
                """
                UPDATE saga_transactions
                SET state = ?,
                    last_error = ?,
                    updated_at = ?
                WHERE order_id = ?
                  AND state = ?
                  AND (
                      NOT EXISTS (
                          SELECT 1 FROM saga_leases l
                          WHERE l.order_id = saga_transactions.order_id
                      )
                      OR EXISTS (
                          SELECT 1 FROM saga_leases l
                          WHERE l.order_id = saga_transactions.order_id
                            AND l.owner_token = ?
                            AND l.expires_at_ms > ?
                      )
                  )
                """,
                (
                    new_state.value,
                    last_error,
                    _now(),
                    str(order_id),
                    expected_state.value,
                    current_saga_lease_token(order_id),
                    time.time_ns() // 1_000_000,
                ),
            )

            if cursor.rowcount != 1:
                raise ValueError(
                    "Saga not found or state changed concurrently"
                )

            row = connection.execute(
                """
                SELECT *
                FROM saga_transactions
                WHERE order_id = ?
                """,
                (str(order_id),),
            ).fetchone()

            return dict(row)


def get_recoverable_sagas() -> list[dict]:
    """
    Devolve todas as Sagas nao terminadas.
    """

    with closing(_connect()) as connection:
        rows = connection.execute(
            """
            SELECT *
            FROM saga_transactions
            WHERE state NOT IN ('COMPLETED', 'ABORTED')
            ORDER BY updated_at, order_id
            """
        ).fetchall()

    return [dict(row) for row in rows]


def get_pending_compensations() -> list[dict]:
    """
    Devolve Sagas que precisam de confirmar
    a libertacao da reserva no Inventory.
    """

    with closing(_connect()) as connection:
        rows = connection.execute(
            """
            SELECT *
            FROM saga_transactions
            WHERE state = 'COMPENSATION_PENDING'
            ORDER BY updated_at, order_id
            """
        ).fetchall()

    return [dict(row) for row in rows]


def complete_saga_with_outbox(
    order: OrderResponse,
    expected_state: SagaState = SagaState.PAYMENT_PENDING,
) -> None:
    """
    Confirma Order, conclui Saga e regista
    OrderCreated na mesma transacao SQLite.

    Apenas deve ser chamada depois de
    confirmar explicitamente Payment SUCCESS.
    """

    if expected_state not in (
        SagaState.PAYMENT_PENDING,
        SagaState.PAYMENT_UNKNOWN,
    ):
        raise ValueError(
            "Saga must be waiting for payment confirmation"
        )

    now = _now()

    with closing(_connect()) as connection:
        with connection:
            saga_cursor = connection.execute(
                """
                UPDATE saga_transactions
                SET state = ?,
                    last_error = NULL,
                    updated_at = ?
                WHERE order_id = ?
                  AND state = ?
                  AND (
                      NOT EXISTS (
                          SELECT 1 FROM saga_leases l
                          WHERE l.order_id = saga_transactions.order_id
                      )
                      OR EXISTS (
                          SELECT 1 FROM saga_leases l
                          WHERE l.order_id = saga_transactions.order_id
                            AND l.owner_token = ?
                            AND l.expires_at_ms > ?
                      )
                  )
                RETURNING created_at
                """,
                (
                    SagaState.COMPLETED.value,
                    now,
                    str(order.order_id),
                    expected_state.value,
                    current_saga_lease_token(order.order_id),
                    time.time_ns() // 1_000_000,
                ),
            )

            saga = saga_cursor.fetchone()
            if saga is None:
                raise ValueError(
                    "Saga not found or not ready for completion"
                )

            order_cursor = connection.execute(
                """
                UPDATE orders
                SET status = ?
                WHERE order_id = ?
                  AND status = ?
                """,
                (
                    OrderStatus.CONFIRMED.value,
                    str(order.order_id),
                    OrderStatus.PENDING.value,
                ),
            )

            if order_cursor.rowcount != 1:
                raise ValueError(
                    "Order not found or not PENDING"
                )

            connection.execute(
                """
                INSERT INTO outbox_events (
                    order_id,
                    event_type,
                    created_at,
                    published_at
                )
                VALUES (?, 'OrderCreated', ?, NULL)
                ON CONFLICT(order_id, event_type) DO NOTHING
                """,
                (
                    str(order.order_id),
                    now,
                ),
            )

    order.status = OrderStatus.CONFIRMED

    # Saga concluida com sucesso.
    saga_transactions_success_total.inc()
    _observe_saga_duration("success", saga["created_at"], now)


def abort_compensated_saga(
    order_id: UUID,
) -> None:
    """
    Finaliza uma compensacao confirmada.

    Atualizacao atomica:
      Saga -> ABORTED
      Order -> FAILED
    """

    now = _now()

    with closing(_connect()) as connection:
        with connection:
            saga_cursor = connection.execute(
                """
                UPDATE saga_transactions
                SET state = ?,
                    last_error = NULL,
                    updated_at = ?
                WHERE order_id = ?
                  AND state = ?
                  AND (
                      NOT EXISTS (
                          SELECT 1 FROM saga_leases l
                          WHERE l.order_id = saga_transactions.order_id
                      )
                      OR EXISTS (
                          SELECT 1 FROM saga_leases l
                          WHERE l.order_id = saga_transactions.order_id
                            AND l.owner_token = ?
                            AND l.expires_at_ms > ?
                      )
                  )
                RETURNING created_at
                """,
                (
                    SagaState.ABORTED.value,
                    now,
                    str(order_id),
                    SagaState.COMPENSATION_PENDING.value,
                    current_saga_lease_token(order_id),
                    time.time_ns() // 1_000_000,
                ),
            )

            saga = saga_cursor.fetchone()
            if saga is None:
                raise ValueError(
                    "Saga is not waiting for compensation"
                )

            order_cursor = connection.execute(
                """
                UPDATE orders
                SET status = ?
                WHERE order_id = ?
                  AND status = ?
                """,
                (
                    OrderStatus.FAILED.value,
                    str(order_id),
                    OrderStatus.PENDING.value,
                ),
            )

            if order_cursor.rowcount != 1:
                raise ValueError(
                    "Order is not PENDING"
                )

    saga_transactions_aborted_total.inc()
    _observe_saga_duration("compensated", saga["created_at"], now)


def abort_saga_without_reservation(
    order_id: UUID,
    expected_state: SagaState,
    reason: str,
) -> None:
    """
    Finaliza uma Saga quando o Inventory
    recusou definitivamente a reserva.

    Atualizacao atomica:
      Saga -> ABORTED
      Order -> FAILED

    Nao executa libertacao de bilhetes.

    So utilizar quando existe garantia de
    que nao ha uma reserva ativa.
    """

    if expected_state not in (
        SagaState.RESERVE_PENDING,
        SagaState.RESERVATION_UNKNOWN,
    ):
        raise ValueError(
            "Invalid state for reservation rejection"
        )

    if SagaState.ABORTED not in ALLOWED_TRANSITIONS[
        expected_state
    ]:
        raise ValueError(
            "Abort transition not allowed"
        )

    now = _now()

    with closing(_connect()) as connection:
        with connection:
            saga_cursor = connection.execute(
                """
                UPDATE saga_transactions
                SET state = ?,
                    last_error = ?,
                    updated_at = ?
                WHERE order_id = ?
                  AND state = ?
                  AND (
                      NOT EXISTS (
                          SELECT 1 FROM saga_leases l
                          WHERE l.order_id = saga_transactions.order_id
                      )
                      OR EXISTS (
                          SELECT 1 FROM saga_leases l
                          WHERE l.order_id = saga_transactions.order_id
                            AND l.owner_token = ?
                            AND l.expires_at_ms > ?
                      )
                  )
                """,
                (
                    SagaState.ABORTED.value,
                    reason,
                    now,
                    str(order_id),
                    expected_state.value,
                    current_saga_lease_token(order_id),
                    time.time_ns() // 1_000_000,
                ),
            )

            if saga_cursor.rowcount != 1:
                raise ValueError(
                    "Saga not found or state changed"
                )

            order_cursor = connection.execute(
                """
                UPDATE orders
                SET status = ?
                WHERE order_id = ?
                  AND status = ?
                """,
                (
                    OrderStatus.FAILED.value,
                    str(order_id),
                    OrderStatus.PENDING.value,
                ),
            )

            if order_cursor.rowcount != 1:
                raise ValueError(
                    "Order not found or not PENDING"
                )

    saga_transactions_aborted_total.inc()
