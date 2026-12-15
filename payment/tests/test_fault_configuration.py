import asyncio
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from pydantic import ValidationError

from main import create_app
from model.fault_configuration import FaultConfiguration
from services.fault_configuration_store import FaultConfigurationStore


class FaultConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "payments.db"
        self.app = create_app(self.path)
        self.client = self.enterContext(TestClient(self.app))
        self.store = self.app.state.payments_service.fault_configuration

    def test_initial_configuration_is_zero(self):
        self.assertEqual(self.store.snapshot().model_dump(), {"error_rate": 0, "delay_seconds": 0})

    def test_replace_and_reset_without_restart(self):
        for payload in (
            {"error_rate": 0.8, "delay_seconds": 10},
            {"error_rate": 1, "delay_seconds": 0.25},
            {"error_rate": 0, "delay_seconds": 0},
        ):
            with self.subTest(payload=payload):
                response = self.client.post("/payments/configure-faults", json=payload)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), payload)
                self.assertEqual(self.store.snapshot().model_dump(), payload)

    def test_invalid_requests_preserve_previous_configuration(self):
        previous = {"error_rate": 0.8, "delay_seconds": 10}
        self.client.post("/payments/configure-faults", json=previous)
        invalid = [{}, {"error_rate": 0}, {"delay_seconds": 0},
                   {**previous, "extra": 1}]
        for field in previous:
            for value in (-0.1, "0", True, False, None, [], {}):
                invalid.append({**previous, field: value})
        invalid.append({**previous, "error_rate": 1.01})
        for payload in invalid:
            with self.subTest(payload=payload):
                response = self.client.post("/payments/configure-faults", json=payload)
                self.assertEqual(response.status_code, 422)
                self.assertIsInstance(response.json()["detail"], list)
                self.assertEqual(self.store.snapshot().model_dump(), previous)

    def test_nonfinite_json_is_rejected_without_mutation(self):
        for field in ("error_rate", "delay_seconds"):
            for token in ("NaN", "Infinity", "-Infinity", "1e999"):
                body = '{"error_rate":0,"delay_seconds":0}'.replace('"' + field + '":0', '"' + field + '":' + token)
                with self.subTest(field=field, token=token):
                    response = self.client.post("/payments/configure-faults", content=body,
                                                headers={"Content-Type": "application/json"})
                    self.assertEqual(response.status_code, 422)
                    self.assertEqual(self.store.snapshot().error_rate, 0)
                    self.assertEqual(self.store.snapshot().delay_seconds, 0)

    def test_model_is_immutable_and_old_snapshot_is_preserved(self):
        original = self.store.snapshot()
        with self.assertRaises(ValidationError):
            original.error_rate = 1
        updated = FaultConfiguration(error_rate=1, delay_seconds=10)
        self.assertIs(self.store.replace(updated), updated)
        self.assertEqual(original.model_dump(), {"error_rate": 0, "delay_seconds": 0})
        self.assertIs(self.store.snapshot(), updated)

    def test_no_arbitrary_maximum_delay(self):
        response = self.client.post("/payments/configure-faults", json={"error_rate": 0, "delay_seconds": 1000000})
        self.assertEqual(response.status_code, 200)

    def test_configuration_does_not_use_repository_or_order_locks(self):
        service = self.app.state.payments_service
        with patch.object(service.repository, "associate_order", side_effect=AssertionError("SQLite called")):
            with patch.object(service.repository, "get_success", side_effect=AssertionError("SQLite called")):
                with patch.object(service.repository, "save_attempt", side_effect=AssertionError("SQLite called")):
                    with patch.object(service.order_locks, "hold", side_effect=AssertionError("Order lock called")):
                        response = self.client.post("/payments/configure-faults", json={"error_rate": 1, "delay_seconds": 10})
        self.assertEqual(response.status_code, 200)
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM payment_orders").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM payment_attempts").fetchone()[0], 0)

    def test_error_configuration_changes_payment_status(self):
        self.client.post("/payments/configure-faults", json={"error_rate": 1, "delay_seconds": 0})
        with patch("services.payments_service.PaymentsService.process",
                   wraps=self.app.state.payments_service.process) as process:
            response = self.client.post("/payments", json={"order_id": str(uuid4()), "amount": "40.00"})
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["status"], "FAILED")
        process.assert_awaited_once()

    def test_applications_are_independent_and_restart_resets_state(self):
        request = {"order_id": str(uuid4()), "amount": "40.00"}
        payment = self.client.post("/payments", json=request).json()
        self.client.post("/payments/configure-faults", json={"error_rate": 0.8, "delay_seconds": 10})
        with TestClient(create_app(self.path)) as other:
            fresh_store = other.app.state.payments_service.fault_configuration
            self.assertEqual(fresh_store.snapshot().model_dump(), {"error_rate": 0, "delay_seconds": 0})
            self.assertEqual(self.store.snapshot().error_rate, 0.8)
            response = other.post("/payments", json=request)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), payment)

    def test_openapi_documents_configuration(self):
        spec = self.client.get("/openapi.json").json()
        operation = spec["paths"]["/payments/configure-faults"]["post"]
        self.assertTrue({"200", "422"} <= operation["responses"].keys())
        schema = spec["components"]["schemas"]["FaultConfiguration"]
        self.assertEqual(set(schema["required"]), {"error_rate", "delay_seconds"})
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["properties"]["error_rate"]["maximum"], 1)
        self.assertEqual(self.client.get("/metrics").status_code, 200)


class ConfigurationConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_updates_return_complete_snapshots(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Path(directory) / "payments.db")
            payloads = [{"error_rate": i / 20, "delay_seconds": i} for i in range(20)]
            async with app.router.lifespan_context(app):
                store = app.state.payments_service.fault_configuration
                applied = []
                replace = store.replace

                def record(configuration, declines=0):
                    result = replace(configuration, declines)
                    applied.append(result)
                    return result

                with patch.object(store, "replace", side_effect=record):
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://payment") as client:
                        responses = await asyncio.gather(*(
                            client.post("/payments/configure-faults", json=payload) for payload in payloads
                        ))
                for response, payload in zip(responses, payloads):
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json(), payload)
                self.assertIs(store.snapshot(), applied[-1])
                self.assertTrue(all(snapshot.model_dump() in payloads for snapshot in applied))


if __name__ == "__main__":
    unittest.main()
