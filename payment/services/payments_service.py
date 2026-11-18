import asyncio
import random
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from uuid import uuid4

from model.payment import Payment, PaymentCreate, PaymentStatus
from repositories.payments_repository import PaymentsRepository
from services.fault_configuration_store import FaultConfigurationStore
from services.order_locks import OrderLocks
from services.thread_operations import complete_thread_operation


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
            failed = rate == 1 or (rate > 0 and self._random() < rate)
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
            return payment, True
