import asyncio
import random
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from uuid import UUID, uuid4

from model.payment import (
    Payment,
    PaymentCreate,
    PaymentLookup,
    PaymentLookupStatus,
    PaymentStatus,
)
from repositories.payments_repository import PaymentsRepository
from services.fault_configuration_store import FaultConfigurationStore
from services.order_locks import OrderLocks
from services.thread_operations import complete_thread_operation


class PaymentDeclined(Exception):
    """A definitive refusal persisted before returning HTTP 422."""


class PaymentsService:
    def __init__(
        self,
        repository: PaymentsRepository,
        random_source: Callable[[], float] | None = None,
        sleep_source: Callable[[float], Awaitable[None]] | None = None,
    ):
        self.repository = repository
        self.order_locks = OrderLocks()
        self.fault_configuration = FaultConfigurationStore()
        self._random = random_source if random_source is not None else random.random
        self._sleep = sleep_source if sleep_source is not None else asyncio.sleep

    async def process(self, request: PaymentCreate) -> tuple[Payment, bool]:
        async with self.order_locks.hold(request.order_id):
            await complete_thread_operation(
                self.repository.associate_order, request.order_id, request.amount,
            )
            previous = await complete_thread_operation(self.repository.get_success, request.order_id)
            if previous is not None:
                return previous, False

            configuration = self.fault_configuration.snapshot()
            rate = configuration.error_rate
            declined = self.fault_configuration.take_decline()
            failed = declined or rate == 1 or (rate > 0 and self._random() < rate)
            if configuration.delay_seconds > 0:
                await self._sleep(configuration.delay_seconds)
            payment = Payment(
                id=uuid4(),
                order_id=request.order_id,
                amount=request.amount,
                status=PaymentStatus.FAILED if failed else PaymentStatus.SUCCESS,
                processed_at=datetime.now(timezone.utc),
            )
            await complete_thread_operation(self.repository.save_attempt, payment)
            if declined:
                raise PaymentDeclined
            return payment, True

    async def cancel_if_unpaid(self, order_id: UUID) -> PaymentLookup:
        success = await complete_thread_operation(self.repository.cancel_if_unpaid, order_id)
        return PaymentLookup(
            order_id=order_id,
            status=PaymentLookupStatus.SUCCESS if success else PaymentLookupStatus.CANCELLED,
            payment=success,
        )

    async def lookup(self, order_id: UUID) -> PaymentLookup:
        """Read-only status of an order's payment; never processes or locks."""
        # Read the lock first: a POST that ends between the reads is then seen
        # as finished (SUCCESS/FAILED) or, at worst, as PROCESSING.
        processing = self.order_locks.is_held(order_id)
        success = await complete_thread_operation(self.repository.get_success, order_id)
        if success is not None:
            return PaymentLookup(
                order_id=order_id, status=PaymentLookupStatus.SUCCESS, payment=success,
            )
        if processing:
            return PaymentLookup(order_id=order_id, status=PaymentLookupStatus.PROCESSING)
        latest = await complete_thread_operation(self.repository.get_latest_attempt, order_id)
        if latest is not None:
            return PaymentLookup(
                order_id=order_id, status=PaymentLookupStatus(latest.status.value), payment=latest,
            )
        return PaymentLookup(order_id=order_id, status=PaymentLookupStatus.NOT_FOUND)
