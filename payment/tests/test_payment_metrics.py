import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from prometheus_client import CONTENT_TYPE_LATEST
from prometheus_client.parser import text_string_to_metric_families

from main import create_app
from model.fault_configuration import FaultConfiguration
from monitoring.metrics import PaymentMetrics
from monitoring.middleware import PaymentMetricsMiddleware


def counters(text):
    return {
        sample.labels["http_status"]: sample.value
        for family in text_string_to_metric_families(text)
        for sample in family.samples
        if sample.name == "payment_requests_total"
    }


class MetricsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "payments.db"
        self.app = create_app(self.path)
        self.client = self.enterContext(TestClient(self.app))
        self.request = {"order_id": str(uuid4()), "amount": "40.00"}

    def counts(self):
        return counters(self.client.get("/metrics").text)

    def test_initial_exposition_content_type_and_labels(self):
        response = self.client.get("/metrics")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], CONTENT_TYPE_LATEST)
        self.assertIn("# HELP payment_requests_total", response.text)
        self.assertIn("# TYPE payment_requests_total counter", response.text)
        self.assertEqual(counters(response.text), dict.fromkeys(("200", "201", "409", "422", "500"), 0))
        for family in text_string_to_metric_families(response.text):
            for sample in family.samples:
                if sample.name == "payment_requests_total":
                    self.assertEqual(set(sample.labels), {"http_status"})
        self.assertIn("# TYPE payment_processing_duration_seconds histogram", response.text)

    def test_each_response_increments_its_status_once(self):
        self.assertEqual(self.client.post("/payments", json=self.request).status_code, 201)
        self.assertEqual(self.client.post("/payments", json=self.request).status_code, 200)
        self.assertEqual(self.client.post("/payments", json={**self.request, "amount": "41.00"}).status_code, 409)
        self.assertEqual(self.client.post("/payments", json={}).status_code, 422)
        self.client.post("/payments/configure-faults", json={"error_rate": 1, "delay_seconds": 0})
        self.assertEqual(self.client.post("/payments", json={**self.request, "order_id": str(uuid4())}).status_code, 500)
        self.assertEqual(self.counts(), dict.fromkeys(("200", "201", "409", "422", "500"), 1))

    def test_storage_error_and_simulated_failure_share_500_without_double_count(self):
        service = self.app.state.payments_service
        self.client.post("/payments/configure-faults", json={"error_rate": 1, "delay_seconds": 0})
        self.assertEqual(self.client.post("/payments", json=self.request).status_code, 500)
        with patch.object(service.repository, "save_attempt", side_effect=OSError("unavailable")):
            with self.assertLogs("controller.payments_controller", level="ERROR"):
                response = self.client.post("/payments", json=self.request)
        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.counts()["500"], 2)
        self.assertEqual(sum(self.counts().values()), 2)

    def test_success_retry_counts_http_requests_not_attempts(self):
        service = self.app.state.payments_service
        with patch.object(service.repository, "save_attempt", wraps=service.repository.save_attempt) as save:
            self.client.post("/payments", json=self.request)
            for _ in range(3):
                self.client.post("/payments", json=self.request)
        self.assertEqual(save.call_count, 1)
        self.assertEqual(self.counts()["201"], 1)
        self.assertEqual(self.counts()["200"], 3)

    def test_non_payment_routes_and_scraping_are_excluded(self):
        before = self.counts()
        for route in ("/", "/docs", "/openapi.json", "/metrics", "/missing", "/payments/configure-faults"):
            self.client.get(route)
        self.client.post("/payments/configure-faults", json={"error_rate": 1, "delay_seconds": 0})
        self.client.post("/payments/configure-faults", json={})
        self.client.post("/missing", json={})
        self.client.post("/metrics")
        self.client.post("/payments/unknown", json={})
        self.assertEqual(self.counts(), before)

    def test_other_methods_and_trailing_slash_redirect_are_excluded(self):
        for method in ("GET", "HEAD", "PUT", "DELETE", "OPTIONS"):
            self.client.request(method, "/payments")
        response = self.client.post("/payments/", json=self.request, follow_redirects=False)
        self.assertEqual(response.status_code, 307)
        self.assertEqual(sum(self.counts().values()), 0)
        self.assertEqual(self.client.post("/payments/", json=self.request).status_code, 201)
        self.assertEqual(self.counts()["201"], 1)
        self.assertEqual(sum(self.counts().values()), 1)

    def test_unexpected_error_before_response_is_counted_once(self):
        app = create_app(self.path)
        with TestClient(app, raise_server_exceptions=False) as client:
            with patch.object(app.state.payments_service, "process", new=AsyncMock(side_effect=RuntimeError("unexpected"))):
                self.assertEqual(client.post("/payments", json=self.request).status_code, 500)
            values = counters(client.get("/metrics").text)
        self.assertEqual(values["500"], 1)
        self.assertEqual(sum(values.values()), 1)

    def test_new_application_resets_registry_and_recovers_persisted_payment(self):
        original = self.client.post("/payments", json=self.request).json()
        with TestClient(create_app(self.path)) as other:
            self.assertEqual(sum(counters(other.get("/metrics").text).values()), 0)
            response = other.post("/payments", json=self.request)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), original)
            self.assertEqual(counters(other.get("/metrics").text)["200"], 1)
        self.assertEqual(self.counts()["200"], 0)
        self.assertEqual(self.counts()["201"], 1)

    def test_scraping_does_not_access_storage_or_order_locks(self):
        service = self.app.state.payments_service
        with patch.object(service.repository, "_connection", side_effect=AssertionError("SQLite called")):
            with patch.object(service.order_locks, "hold", side_effect=AssertionError("Order lock called")):
                self.assertEqual(self.client.get("/metrics").status_code, 200)

    def test_openapi_exposes_monitoring_route(self):
        spec = self.client.get("/openapi.json").json()
        self.assertEqual(spec["paths"]["/metrics"]["get"]["tags"], ["Monitoring"])
        self.assertTrue({"/", "/payments", "/payments/configure-faults"} <= spec["paths"].keys())


class AsyncMetricsTests(unittest.IsolatedAsyncioTestCase):
    async def test_twenty_concurrent_payments_count_one_201_and_nineteen_200(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Path(directory) / "payments.db")
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://payment") as client:
                    request = {"order_id": str(uuid4()), "amount": "40.00"}
                    responses = await asyncio.gather(*(client.post("/payments", json=request) for _ in range(20)))
                    self.assertEqual(sum(r.status_code == 201 for r in responses), 1)
                    values = counters((await client.get("/metrics")).text)
                    self.assertEqual(values["201"], 1)
                    self.assertEqual(values["200"], 19)
                    self.assertEqual(sum(values.values()), 20)

    async def test_scrape_during_delayed_payment_does_not_count_until_response(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Path(directory) / "payments.db")
            async with app.router.lifespan_context(app):
                entered, release = asyncio.Event(), asyncio.Event()

                async def sleep(seconds):
                    entered.set()
                    await release.wait()

                service = app.state.payments_service
                service._sleep = sleep
                service.fault_configuration.replace(FaultConfiguration(error_rate=0, delay_seconds=10))
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://payment") as client:
                    task = asyncio.create_task(client.post("/payments", json={"order_id": str(uuid4()), "amount": "40.00"}))
                    try:
                        await asyncio.wait_for(entered.wait(), 3)
                        response = await asyncio.wait_for(client.get("/metrics"), 3)
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(sum(counters(response.text).values()), 0)
                        release.set()
                        self.assertEqual((await task).status_code, 201)
                        self.assertEqual(counters((await client.get("/metrics")).text)["201"], 1)
                    finally:
                        release.set()
                        await asyncio.gather(task, return_exceptions=True)

    async def test_cancellation_before_or_after_start_does_not_invent_500(self):
        for response_started in (False, True):
            with self.subTest(response_started=response_started):
                metrics = PaymentMetrics()
                entered = asyncio.Event()

                async def app(scope, receive, send):
                    if response_started:
                        await send({"type": "http.response.start", "status": 201, "headers": []})
                    entered.set()
                    await asyncio.Event().wait()

                async def receive():
                    return {"type": "http.request", "body": b""}

                async def send(message):
                    pass

                task = asyncio.create_task(PaymentMetricsMiddleware(app, metrics)(
                    {"type": "http", "method": "POST", "path": "/payments"}, receive, send,
                ))
                await asyncio.wait_for(entered.wait(), 3)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertEqual(metrics.registry.get_sample_value("payment_requests_total", {"http_status": "500"}), 0)
                self.assertEqual(metrics.registry.get_sample_value("payment_requests_total", {"http_status": "201"}), int(response_started))

    async def test_error_after_response_start_is_not_counted_twice(self):
        metrics = PaymentMetrics()

        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": 201, "headers": []})
            raise RuntimeError("body failed")

        async def receive():
            return {"type": "http.request", "body": b""}

        async def send(message):
            pass

        with self.assertRaises(RuntimeError):
            await PaymentMetricsMiddleware(app, metrics)(
                {"type": "http", "method": "POST", "path": "/payments"}, receive, send,
            )
        self.assertEqual(metrics.registry.get_sample_value("payment_requests_total", {"http_status": "201"}), 1)
        self.assertEqual(metrics.registry.get_sample_value("payment_requests_total", {"http_status": "500"}), 0)


if __name__ == "__main__":
    unittest.main()
