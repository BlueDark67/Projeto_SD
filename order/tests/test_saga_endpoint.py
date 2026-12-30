
import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import storage

from fastapi.testclient import TestClient
from starlette.datastructures import State

from main import app, create_order, get_ticket_price
from resilience.circuit_breaker import CircuitBreaker, CircuitOpenError
from models.order import OrderCreate, OrderStatus
from services.saga_storage import SagaState, get_saga


@pytest.fixture
def database(tmp_path, monkeypatch):
    async def cancel(order_id):
        return httpx.Response(200, json={"order_id": str(order_id), "status": "CANCELLED"})

    monkeypatch.setattr("services.saga_orchestrator.cancel_payment", cancel)
    catalog = AsyncMock()
    catalog.get.return_value = httpx.Response(
        200, json={"base_price": "12.35"}, request=httpx.Request("GET", "http://catalog/events/1")
    )
    monkeypatch.setattr(app, "state", State({
        "catalog": catalog,
        "prices": {},
        "outbox_ready": asyncio.Event(),
        "reservation_slots": asyncio.Semaphore(16),
    }))
    path = str(tmp_path / "orders.db")

    monkeypatch.setattr(
        storage,
        "DATABASE_PATH",
        path,
    )

    yield

    keeper = storage._keeper_connections.pop(
        path, None
    )

    if keeper is not None:
        keeper.close()

    storage._initialized_paths.discard(path)


@pytest.fixture
def client(database):
    # Nao inicia workers em background.
    return TestClient(app)


@pytest.fixture
def order_data():
    return {
        "event_id": 1,
        "quantity": 2,
        "email": "saga-endpoint@example.com",
    }


def inventory_response(code, body):
    return httpx.Response(
        status_code=code,
        json=body,
        request=httpx.Request(
            "POST",
            "http://inventory:8005/inventory/reserve",
        ),
    )


def payment_response(code, body):
    return httpx.Response(
        status_code=code,
        json=body,
        request=httpx.Request(
            "POST",
            "http://payment:8004/payments",
        ),
    )


def successful_reservation(order_id, event_id, quantity):
    return inventory_response(
        200,
        {
            "order_id": str(order_id),
            "event_id": event_id,
            "quantity": quantity,
            "status": "RESERVED",
        },
    )


def saved_order_and_saga():
    orders = storage.get_all_orders()

    assert len(orders) == 1

    order = orders[0]
    saga = get_saga(order.order_id)

    assert saga is not None

    return order, saga


@pytest.mark.asyncio
async def test_reservation_queue_precedes_saga_and_excludes_payment(
    database, order_data, monkeypatch
):
    app.state.reservation_slots = asyncio.Semaphore(1)
    reserving = asyncio.Event()
    allow_reservation = asyncio.Event()
    paying = asyncio.Event()
    allow_payment = asyncio.Event()

    async def reserve(order_id, event_id, quantity):
        if reserving.is_set():
            return inventory_response(409, {"detail": {"code": "INSUFFICIENT_STOCK"}})
        reserving.set()
        await allow_reservation.wait()
        return successful_reservation(order_id, event_id, quantity)

    async def pay(*args, **kwargs):
        paying.set()
        await allow_payment.wait()
        return payment_response(201, {"status": "SUCCESS"})

    with (
        patch("services.saga_orchestrator.reserve_inventory", reserve),
        patch("services.saga_orchestrator.process_payment", pay),
    ):
        requests = [
            asyncio.create_task(create_order(OrderCreate(**order_data)))
            for _ in range(2)
        ]
        try:
            await asyncio.wait_for(reserving.wait(), 2)
            # The queued request must not create recoverable state.
            assert len(storage.get_all_orders()) == 1
            allow_reservation.set()
            await asyncio.wait_for(paying.wait(), 2)
            # Another Saga of the event holds the ticket: the refusal waits for it.
            await asyncio.sleep(0.05)
            assert not requests[1].done()
            allow_payment.set()
            assert (await requests[0]).status == OrderStatus.CONFIRMED
            assert (await asyncio.wait_for(requests[1], 2)).status_code == 409
        finally:
            for task in requests:
                task.cancel()
            await asyncio.gather(*requests, return_exceptions=True)


@pytest.mark.asyncio
async def test_checkout_limit_is_per_event_and_held_until_payment(database, order_data, monkeypatch):
    monkeypatch.setattr("main.MAX_CHECKOUTS_PER_EVENT", 1)
    paying = asyncio.Event()
    resume = asyncio.Event()

    async def pay(*args, **kwargs):
        if not paying.is_set():
            paying.set()
            await resume.wait()
        return payment_response(201, {"status": "SUCCESS"})

    with (
        patch("services.saga_orchestrator.reserve_inventory", side_effect=successful_reservation),
        patch("services.saga_orchestrator.process_payment", pay),
    ):
        first = asyncio.create_task(create_order(OrderCreate(**order_data)))
        await asyncio.wait_for(paying.wait(), 2)
        queued = asyncio.create_task(create_order(OrderCreate(**order_data)))
        try:
            other = OrderCreate(**{**order_data, "event_id": 2})
            assert (await asyncio.wait_for(create_order(other), 2)).status == OrderStatus.CONFIRMED
            assert len(storage.get_all_orders()) == 2
            assert not queued.done()
        finally:
            resume.set()
            results = await asyncio.wait_for(asyncio.gather(first, queued), 2)
        assert all(result.status == OrderStatus.CONFIRMED for result in results)


@pytest.mark.parametrize("event_id,price,total", [
    (1, "142.72", "285.44"),
    (2, "18.69", "37.38"),
])
def test_endpoint_success(client, order_data, event_id, price, total):
    order_data.update(event_id=event_id, base_price="0.01", total_amount="0.02")
    app.state.catalog.get.return_value = httpx.Response(
        200, json={"id": event_id, "base_price": price},
        request=httpx.Request("GET", f"http://catalog/events/{event_id}"),
    )

    async def reserve(order_id, event_id, quantity):
        return successful_reservation(
            order_id, event_id, quantity
        )

    payment = payment_response(
        201,
        {"status": "SUCCESS"},
    )

    with (
        patch(
            "services.saga_orchestrator.reserve_inventory",
            new_callable=AsyncMock,
            side_effect=reserve,
        ) as inventory_mock,
        patch(
            "services.saga_orchestrator.process_payment",
            new_callable=AsyncMock,
            return_value=payment,
        ) as payment_mock,
    ):
        response = client.post(
            "/orders",
            json=order_data,
        )

    assert response.status_code == 201
    assert response.json()["status"] == "CONFIRMED"

    inventory_mock.assert_awaited_once()
    assert app.state.outbox_ready.is_set()

    order, saga = saved_order_and_saga()
    app.state.catalog.get.assert_awaited_once_with(f"/events/{event_id}")
    assert Decimal(response.json()["total_amount"]) == order.total_amount == Decimal(total)
    payment_mock.assert_awaited_once_with(order.order_id, Decimal(total))

    assert order.status == OrderStatus.CONFIRMED
    assert saga["state"] == SagaState.COMPLETED.value

    events = storage.get_pending_outbox_events()

    assert len(events) == 1
    assert events[0]["event_type"] == "OrderCreated"


@pytest.mark.parametrize("status,body,expected", [
    (404, {}, 404),
    (500, {}, 503),
    (200, {}, 502),
    (200, {"base_price": "1.234"}, 502),
    (200, {"base_price": "0.00"}, 502),
])
def test_catalog_error_before_reservation(client, order_data, status, body, expected):
    app.state.catalog.get.return_value = httpx.Response(
        status, json=body, request=httpx.Request("GET", "http://catalog/events/1")
    )
    with patch("main.reserve_for_saga") as reserve:
        assert client.post("/orders", json=order_data).status_code == expected
        reserve.assert_not_awaited()
    assert not storage.get_all_orders()


def test_catalog_timeout_is_logged_with_cause(client, order_data, caplog):
    app.state.catalog.get.side_effect = httpx.ReadTimeout("slow")
    with patch("main.reserve_for_saga") as reserve, caplog.at_level("WARNING", logger="main"):
        response = client.post("/orders", json=order_data)

    assert response.status_code == 503
    assert response.json() == {"detail": "Catalog unavailable"}
    reserve.assert_not_awaited()
    assert "Catalog lookup failed for event 1: ReadTimeout" in caplog.text


@pytest.mark.asyncio
async def test_catalog_price_is_reused_per_event_until_expiry(database):
    with patch("main.time") as clock:
        clock.monotonic.return_value = 10
        assert await get_ticket_price(1) == Decimal("12.35")
        app.state.catalog.get.return_value = httpx.Response(
            200, json={"base_price": "17.90"}, request=httpx.Request("GET", "http://catalog")
        )
        clock.monotonic.return_value = 14
        assert await get_ticket_price(1) == Decimal("12.35")
        assert await get_ticket_price(2) == Decimal("17.90")
        clock.monotonic.return_value = 15
        assert await get_ticket_price(1) == Decimal("17.90")
        assert app.state.catalog.get.await_count == 3


def test_endpoint_insufficient_stock(client, order_data):

    unavailable = inventory_response(
        409,
        {
            "detail": {
                "code": "INSUFFICIENT_STOCK",
                "message": "Not enough tickets available",
            }
        },
    )

    with (
        patch(
            "services.saga_orchestrator.reserve_inventory",
            new_callable=AsyncMock,
            return_value=unavailable,
        ) as inventory_mock,
        patch(
            "services.saga_orchestrator.process_payment",
            new_callable=AsyncMock,
        ) as payment_mock,
    ):
        response = client.post(
            "/orders",
            json=order_data,
        )

    assert response.status_code == 409
    assert response.json()["status"] == "FAILED"

    inventory_mock.assert_awaited_once()
    payment_mock.assert_not_awaited()

    order, saga = saved_order_and_saga()

    assert order.status == OrderStatus.FAILED
    assert saga["state"] == SagaState.ABORTED.value

    assert storage.get_pending_outbox_events() == []


def test_endpoint_inventory_timeout(client, order_data):

    timeout = httpx.ReadTimeout(
        "Inventory timeout",
        request=httpx.Request(
            "POST",
            "http://inventory:8005/inventory/reserve",
        ),
    )

    with (
        patch(
            "services.saga_orchestrator.reserve_inventory",
            new_callable=AsyncMock,
            side_effect=timeout,
        ),
        patch(
            "services.saga_orchestrator.process_payment",
            new_callable=AsyncMock,
        ) as payment_mock,
    ):
        response = client.post(
            "/orders",
            json=order_data,
        )

    assert response.status_code == 503
    assert response.json()["status"] == "PENDING"

    payment_mock.assert_not_awaited()

    order, saga = saved_order_and_saga()

    assert order.status == OrderStatus.PENDING
    assert saga["state"] == (
        SagaState.RESERVATION_UNKNOWN.value
    )


def test_endpoint_payment_timeout(client, order_data):

    async def reserve(order_id, event_id, quantity):
        return successful_reservation(
            order_id, event_id, quantity
        )

    timeout = httpx.ReadTimeout(
        "Payment timeout",
        request=httpx.Request(
            "POST",
            "http://payment:8004/payments",
        ),
    )

    with (
        patch(
            "services.saga_orchestrator.reserve_inventory",
            new_callable=AsyncMock,
            side_effect=reserve,
        ),
        patch(
            "services.saga_orchestrator.process_payment",
            new_callable=AsyncMock,
            side_effect=timeout,
        ),
        patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
        ) as release_mock,
    ):
        response = client.post(
            "/orders",
            json=order_data,
        )

    assert response.status_code == 503
    assert response.json()["status"] == "PENDING"

    release_mock.assert_not_awaited()

    order, saga = saved_order_and_saga()

    assert order.status == OrderStatus.PENDING
    assert saga["state"] == SagaState.PAYMENT_UNKNOWN.value

    assert storage.get_pending_outbox_events() == []


def test_endpoint_payment_rejected(client, order_data):

    async def reserve(order_id, event_id, quantity):
        return successful_reservation(
            order_id, event_id, quantity
        )

    async def release(order_id):
        return httpx.Response(
            200,
            json={
                "order_id": str(order_id),
                "status": "RELEASED",
            },
            request=httpx.Request(
                "POST",
                "http://inventory:8005/inventory/release",
            ),
        )

    rejected = payment_response(
        422,
        {"detail": "Payment rejected"},
    )

    with (
        patch(
            "services.saga_orchestrator.reserve_inventory",
            new_callable=AsyncMock,
            side_effect=reserve,
        ),
        patch(
            "services.saga_orchestrator.process_payment",
            new_callable=AsyncMock,
            return_value=rejected,
        ),
        patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            side_effect=release,
        ) as release_mock,
    ):
        response = client.post(
            "/orders",
            json=order_data,
        )

    assert response.status_code == 502
    assert response.json()["status"] == "FAILED"

    release_mock.assert_awaited_once()

    order, saga = saved_order_and_saga()

    assert order.status == OrderStatus.FAILED
    assert saga["state"] == SagaState.ABORTED.value

    assert storage.get_pending_outbox_events() == []


def test_already_open_circuit_aborts_before_reservation(client, order_data):
    breaker = CircuitBreaker(recovery_timeout=60)
    breaker._open("Payment unavailable")
    with (
        patch("main.circuit_breaker", breaker),
        patch("services.saga_orchestrator.reserve_inventory") as reserve,
        patch("services.saga_orchestrator.release_inventory") as release,
        patch("services.saga_orchestrator.process_payment") as pay,
    ):
        response = client.post("/orders", json=order_data)

    assert response.status_code == 503
    assert response.json() == {"error": "Payment system unavailable, try again later"}
    reserve.assert_not_awaited()
    release.assert_not_awaited()
    pay.assert_not_awaited()
    order, saga = saved_order_and_saga()
    assert order.status == OrderStatus.FAILED
    assert saga["state"] == SagaState.ABORTED.value
    assert storage.get_pending_outbox_events() == []


def test_endpoint_circuit_open_returns_statement_payload(client, order_data):

    async def reserve(order_id, event_id, quantity):
        return successful_reservation(
            order_id, event_id, quantity
        )

    async def release(order_id):
        return httpx.Response(
            200,
            json={
                "order_id": str(order_id),
                "status": "RELEASED",
            },
            request=httpx.Request(
                "POST",
                "http://inventory:8005/inventory/release",
            ),
        )

    with (
        patch(
            "services.saga_orchestrator.reserve_inventory",
            new_callable=AsyncMock,
            side_effect=reserve,
        ),
        patch(
            "services.saga_orchestrator.process_payment",
            new_callable=AsyncMock,
            side_effect=CircuitOpenError("open"),
        ),
        patch(
            "services.saga_orchestrator.release_inventory",
            new_callable=AsyncMock,
            side_effect=release,
        ) as release_mock,
    ):
        response = client.post(
            "/orders",
            json=order_data,
        )

    assert response.status_code == 503
    assert response.json() == {
        "error": "Payment system unavailable, try again later"
    }

    release_mock.assert_awaited_once()

    order, saga = saved_order_and_saga()

    assert order.status == OrderStatus.FAILED
    assert saga["state"] == SagaState.ABORTED.value
    assert storage.get_pending_outbox_events() == []


class FakeInventory:
    """Stock of N tickets: reserve holds one, release returns it (idempotent by order_id)."""

    def __init__(self, tickets):
        self.available = tickets
        self.held = set()

    async def reserve(self, order_id, event_id, quantity):
        if order_id in self.held:
            return successful_reservation(order_id, event_id, quantity)
        if self.available < quantity:
            return inventory_response(409, {"detail": {"code": "INSUFFICIENT_STOCK"}})
        self.available -= quantity
        self.held.add(order_id)
        return successful_reservation(order_id, event_id, quantity)

    async def release(self, order_id):
        if order_id in self.held:
            self.held.discard(order_id)
            self.available += 1
        return httpx.Response(
            200, json={"order_id": str(order_id), "status": "RELEASED"},
            request=httpx.Request("POST", "http://inventory:8005/inventory/release"),
        )


@pytest.mark.asyncio
async def test_no_stock_waits_for_inflight_saga_that_releases(database, order_data):
    inventory = FakeInventory(1)
    paying = asyncio.Event()
    decline = asyncio.Event()
    calls = 0

    async def pay(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            paying.set()
            await decline.wait()
            return payment_response(422, {"detail": "Payment rejected"})
        return payment_response(201, {"status": "SUCCESS"})

    with (
        patch("services.saga_orchestrator.reserve_inventory", inventory.reserve),
        patch("services.saga_orchestrator.release_inventory", inventory.release),
        patch("services.saga_orchestrator.process_payment", pay),
    ):
        first = asyncio.create_task(create_order(OrderCreate(**{**order_data, "quantity": 1})))
        await asyncio.wait_for(paying.wait(), 2)
        second = asyncio.create_task(create_order(OrderCreate(**{**order_data, "quantity": 1})))
        await asyncio.sleep(0.05)
        # The ticket is held by a Saga that may still compensate: not a definitive 409.
        assert not second.done()
        decline.set()
        first_result = await asyncio.wait_for(first, 2)
        second_result = await asyncio.wait_for(second, 2)

    assert first_result.status_code == 502
    assert second_result.status == OrderStatus.CONFIRMED


@pytest.mark.asyncio
async def test_no_stock_is_definitive_when_nothing_else_is_in_flight(database, order_data):
    inventory = FakeInventory(0)
    pay = AsyncMock()

    with (
        patch("services.saga_orchestrator.reserve_inventory", inventory.reserve),
        patch("services.saga_orchestrator.process_payment", pay),
    ):
        response = await asyncio.wait_for(create_order(OrderCreate(**{**order_data, "quantity": 1})), 2)

    assert response.status_code == 409
    pay.assert_not_awaited()


@pytest.mark.asyncio
async def test_sold_out_buyers_do_not_wait_for_each_other(database, order_data):
    inventory = FakeInventory(0)
    paying = AsyncMock()
    all_started = asyncio.Event()
    calls = 0

    async def reserve(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 4:
            all_started.set()
        await all_started.wait()
        return await inventory.reserve(**kwargs)

    with (
        patch("services.saga_orchestrator.reserve_inventory", reserve),
        patch("services.saga_orchestrator.process_payment", paying),
    ):
        results = await asyncio.wait_for(asyncio.gather(*[
            create_order(OrderCreate(**order_data)) for _ in range(4)
        ]), 2)

    assert [r.status_code for r in results] == [409] * 4
    assert calls == 4
    paying.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout_first", [False, True], ids=["confirmed", "stock-timeout"])
async def test_no_stock_while_another_buyer_holds_the_ticket(database, order_data, timeout_first):
    inventory = FakeInventory(1)
    paying = asyncio.Event()
    resume = asyncio.Event()

    async def pay(*args, **kwargs):
        paying.set()
        await resume.wait()
        return payment_response(201, {"status": "SUCCESS"})

    with (
        patch("main.STOCK_WAIT_SECONDS", 0.05 if timeout_first else 10),
        patch("services.saga_orchestrator.reserve_inventory", inventory.reserve),
        patch("services.saga_orchestrator.process_payment", pay),
    ):
        first = asyncio.create_task(create_order(OrderCreate(**{**order_data, "quantity": 1})))
        await asyncio.wait_for(paying.wait(), 2)
        second = asyncio.create_task(create_order(OrderCreate(**{**order_data, "quantity": 1})))
        if timeout_first:
            assert (await asyncio.wait_for(second, 2)).status_code == 409
            assert not first.done()
        else:
            await asyncio.sleep(0.05)
            assert not second.done()
        resume.set()
        assert (await asyncio.wait_for(first, 2)).status == OrderStatus.CONFIRMED
        assert (await asyncio.wait_for(second, 2)).status_code == 409


@pytest.mark.asyncio
async def test_burst_of_orders_confirms_exactly_the_available_tickets(database, order_data):
    tickets, requests = 5, 40
    inventory = FakeInventory(tickets)
    approved = 0

    async def pay(*args, **kwargs):
        nonlocal approved
        await asyncio.sleep(0)
        # Decline the first requests - tickets payments, approve the rest.
        if approved < requests - tickets:
            approved += 1
            return payment_response(422, {"detail": "Payment rejected"})
        return payment_response(201, {"status": "SUCCESS"})

    with (
        patch("services.saga_orchestrator.reserve_inventory", inventory.reserve),
        patch("services.saga_orchestrator.release_inventory", inventory.release),
        patch("services.saga_orchestrator.process_payment", pay),
        patch("main.MAX_CHECKOUTS_PER_EVENT", 5),
    ):
        results = await asyncio.wait_for(asyncio.gather(*[
            create_order(OrderCreate(**{**order_data, "quantity": 1})) for _ in range(requests)
        ]), 10)

    confirmed = [r for r in results if getattr(r, "status", None) == OrderStatus.CONFIRMED]
    stock_errors = [r for r in results if getattr(r, "status_code", None) == 409]
    assert len(confirmed) == tickets
    assert len(stock_errors) == 0
    assert inventory.available == 0
