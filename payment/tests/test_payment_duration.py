import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families

from main import create_app
from model.fault_configuration import FaultConfiguration
from monitoring.metrics import DURATION_BUCKETS, PaymentMetrics
from monitoring.middleware import PaymentMetricsMiddleware


PREFIX = "payment_processing_duration_seconds"


def samples(text):
    return [sample for family in text_string_to_metric_families(text) for sample in family.samples]


def value(text, name, labels=None):
    return next(sample.value for sample in samples(text) if sample.name == name and sample.labels == (labels or {}))


def assert_aligned(test, text):
    requests = sum(sample.value for sample in samples(text) if sample.name == "payment_requests_total")
    test.assertEqual(value(text, PREFIX + "_count"), requests)


class DurationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "payments.db"
        self.app = create_app(self.path)
        self.client = self.enterContext(TestClient(self.app))
        self.request = {"order_id": str(uuid4()), "amount": "40.00"}

    def scrape(self):
        return self.client.get("/metrics").text

    def test_initial_histogram_buckets_and_labels(self):
        text = self.scrape()
        self.assertIn("# TYPE " + PREFIX + " histogram", text)
        self.assertEqual(value(text, PREFIX + "_count"), 0)
        self.assertEqual(value(text, PREFIX + "_sum"), 0)
        buckets = [sample for sample in samples(text) if sample.name == PREFIX + "_bucket"]
        self.assertEqual([float(sample.labels["le"]) for sample in buckets], list(DURATION_BUCKETS))
        self.assertTrue(all(sample.value == 0 and set(sample.labels) == {"le"} for sample in buckets))
        for sample in samples(text):
            if sample.name.startswith(PREFIX) and sample.name != PREFIX + "_bucket":
                self.assertEqual(sample.labels, {})

    def test_each_payment_response_is_observed_with_exact_duration(self):
        requests = [self.request, self.request, {**self.request, "amount": "41.00"}, {}]
        for request, status in zip(requests, (201, 200, 409, 422)):
            with patch("monitoring.middleware.perf_counter", side_effect=[10, 10.25]):
                self.assertEqual(self.client.post("/payments", json=request).status_code, status)
        self.client.post("/payments/configure-faults", json={"error_rate": 1, "delay_seconds": 0})
        with patch("monitoring.middleware.perf_counter", side_effect=[20, 20.25]):
            self.assertEqual(self.client.post("/payments", json={**self.request, "order_id": str(uuid4())}).status_code, 500)
        text = self.scrape()
        self.assertEqual(value(text, PREFIX + "_count"), 5)
        self.assertEqual(value(text, PREFIX + "_sum"), 1.25)
        self.assertEqual(value(text, PREFIX + "_bucket", {"le": "0.1"}), 0)
        self.assertEqual(value(text, PREFIX + "_bucket", {"le": "0.25"}), 5)
        self.assertEqual(value(text, PREFIX + "_bucket", {"le": "+Inf"}), 5)
        assert_aligned(self, text)

    def test_storage_error_is_observed_once(self):
        with patch.object(self.app.state.payments_service.repository, "save_attempt", side_effect=OSError("unavailable")):
            with patch("monitoring.middleware.perf_counter", side_effect=[0, 0.5]):
                with self.assertLogs("controller.payments_controller", level="ERROR"):
                    self.assertEqual(self.client.post("/payments", json=self.request).status_code, 500)
        text = self.scrape()
        self.assertEqual(value(text, PREFIX + "_sum"), 0.5)
        self.assertEqual(value(text, PREFIX + "_count"), 1)
        assert_aligned(self, text)

    def test_exclusions_do_not_read_clock_or_change_histogram(self):
        before = self.scrape()
        with patch("monitoring.middleware.perf_counter", side_effect=AssertionError("Excluded request measured")):
            for route in ("/", "/metrics", "/docs", "/openapi.json", "/missing", "/payments"):
                self.client.get(route)
            self.client.post("/payments/configure-faults", json={})
            self.client.post("/payments/configure-faults", json={"error_rate": 0, "delay_seconds": 0})
            self.client.post("/missing", json={})
            self.assertEqual(self.client.post("/payments/", json=self.request, follow_redirects=False).status_code, 307)
        self.assertEqual(self.scrape(), before)

    def test_new_application_has_independent_empty_histogram_and_keeps_payment(self):
        original = self.client.post("/payments", json=self.request).json()
        with TestClient(create_app(self.path)) as other:
            text = other.get("/metrics").text
            self.assertEqual(value(text, PREFIX + "_count"), 0)
            self.assertEqual(value(text, PREFIX + "_sum"), 0)
            response = other.post("/payments", json=self.request)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), original)
            self.assertEqual(value(other.get("/metrics").text, PREFIX + "_count"), 1)
        self.assertEqual(value(self.scrape(), PREFIX + "_count"), 1)

    def test_unexpected_error_before_response_is_observed(self):
        app = create_app(self.path)
        with TestClient(app, raise_server_exceptions=False) as client:
            with patch.object(app.state.payments_service, "process", new=AsyncMock(side_effect=RuntimeError("unexpected"))):
                with patch("monitoring.middleware.perf_counter", side_effect=[5, 6]):
                    self.assertEqual(client.post("/payments", json=self.request).status_code, 500)
            text = client.get("/metrics").text
        self.assertEqual(value(text, PREFIX + "_sum"), 1)
        self.assertEqual(value(text, PREFIX + "_count"), 1)
        assert_aligned(self, text)


class AsyncDurationTests(unittest.IsolatedAsyncioTestCase):
    async def test_artificial_delay_and_lock_wait_are_included_once_per_response(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Path(directory) / "payments.db")
            async with app.router.lifespan_context(app):
                service = app.state.payments_service
                service.fault_configuration.replace(FaultConfiguration(error_rate=0, delay_seconds=10))
                entered, release = asyncio.Event(), asyncio.Event()
                clock = [0.0]

                async def sleep(seconds):
                    self.assertEqual(seconds, 10)
                    entered.set()
                    await release.wait()

                service._sleep = sleep
                request = {"order_id": str(uuid4()), "amount": "40.00"}
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://payment") as client:
                    tasks = []
                    with patch("monitoring.middleware.perf_counter", side_effect=lambda: clock[0]):
                        try:
                            first = asyncio.create_task(client.post("/payments", json=request))
                            tasks.append(first)
                            await asyncio.wait_for(entered.wait(), 3)
                            clock[0] = 2.0
                            second = asyncio.create_task(client.post("/payments", json=request))
                            tasks.append(second)

                            async def waiting():
                                while next(iter(service.order_locks._entries.values())).references < 2:
                                    await asyncio.sleep(0)

                            await asyncio.wait_for(waiting(), 3)
                            text = (await client.get("/metrics")).text
                            self.assertEqual(value(text, PREFIX + "_count"), 0)
                            self.assertEqual(value(text, PREFIX + "_sum"), 0)
                            clock[0] = 12.0
                            release.set()
                            responses = await asyncio.gather(*tasks)
                            self.assertEqual([r.status_code for r in responses], [201, 200])
                        finally:
                            release.set()
                            await asyncio.gather(*tasks, return_exceptions=True)
                    text = (await client.get("/metrics")).text
                self.assertEqual(value(text, PREFIX + "_count"), 2)
                self.assertEqual(value(text, PREFIX + "_sum"), 22)
                self.assertEqual(value(text, PREFIX + "_bucket", {"le": "10.0"}), 1)
                self.assertEqual(value(text, PREFIX + "_bucket", {"le": "15.0"}), 2)
                assert_aligned(self, text)

    async def test_failed_payment_includes_artificial_delay(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Path(directory) / "payments.db")
            async with app.router.lifespan_context(app):
                clock = [10.0]

                async def sleep(seconds):
                    self.assertEqual(seconds, 0.5)
                    clock[0] += seconds

                service = app.state.payments_service
                service._sleep = sleep
                service.fault_configuration.replace(FaultConfiguration(error_rate=1, delay_seconds=0.5))
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://payment") as client:
                    with patch("monitoring.middleware.perf_counter", side_effect=lambda: clock[0]):
                        response = await client.post("/payments", json={"order_id": str(uuid4()), "amount": "40.00"})
                    self.assertEqual(response.status_code, 500)
                    text = (await client.get("/metrics")).text
                self.assertEqual(value(text, PREFIX + "_sum"), 0.5)
                self.assertEqual(value(text, PREFIX + "_count"), 1)
                assert_aligned(self, text)

    async def test_concurrent_requests_preserve_counter_histogram_alignment(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Path(directory) / "payments.db")
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://payment") as client:
                    request = {"order_id": str(uuid4()), "amount": "40.00"}
                    await asyncio.gather(*(client.post("/payments", json=request) for _ in range(20)))
                    text = (await client.get("/metrics")).text
                self.assertEqual(value(text, PREFIX + "_count"), 20)
                self.assertGreater(value(text, PREFIX + "_sum"), 0)
                assert_aligned(self, text)

    async def test_cancellation_or_error_after_start_does_not_duplicate_observation(self):
        for mode in ("cancel_before", "cancel_after", "error_after"):
            with self.subTest(mode=mode):
                metrics = PaymentMetrics()
                entered = asyncio.Event()

                async def app(scope, receive, send):
                    if mode != "cancel_before":
                        await send({"type": "http.response.start", "status": 201, "headers": []})
                    entered.set()
                    if mode == "error_after":
                        raise RuntimeError("body failed")
                    await asyncio.Event().wait()

                async def receive():
                    return {"type": "http.request", "body": b""}

                async def send(message):
                    pass

                with patch("monitoring.middleware.perf_counter", side_effect=[1, 1.25]):
                    task = asyncio.create_task(PaymentMetricsMiddleware(app, metrics)(
                        {"type": "http", "method": "POST", "path": "/payments"}, receive, send,
                    ))
                    await asyncio.wait_for(entered.wait(), 3)
                    if mode == "error_after":
                        with self.assertRaises(RuntimeError):
                            await task
                    else:
                        task.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await task
                observed = int(mode != "cancel_before")
                self.assertEqual(metrics.registry.get_sample_value(PREFIX + "_count"), observed)
                self.assertEqual(metrics.registry.get_sample_value(PREFIX + "_sum"), observed * 0.25)
                self.assertEqual(metrics.registry.get_sample_value("payment_requests_total", {"http_status": "500"}), 0)


if __name__ == "__main__":
    unittest.main()
