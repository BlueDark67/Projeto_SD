import asyncio
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from main import create_app
from model.fault_configuration import FaultConfiguration
from model.payment import Payment, PaymentCreate, PaymentStatus
from repositories.payments_repository import PaymentsRepository
from services.payments_service import PaymentsService


class SimulatedErrorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "payments.db"
        self.app = create_app(self.path)
        self.client = self.enterContext(TestClient(self.app))
        self.service = self.app.state.payments_service
        self.request = {"order_id": str(uuid4()), "amount": "40.00"}

    def configure(self, rate, delay=0):
        response = self.client.post("/payments/configure-faults", json={
            "error_rate": rate, "delay_seconds": delay,
        })
        self.assertEqual(response.status_code, 200)

    def attempts(self):
        with closing(sqlite3.connect(self.path)) as connection:
            connection.row_factory = sqlite3.Row
            return [dict(row) for row in connection.execute("SELECT * FROM payment_attempts")]

    def test_limited_declines_are_persisted_and_reset(self):
        config = {"error_rate": 0, "delay_seconds": 0}
        url = "/payments/configure-faults?declines=1"
        self.assertEqual(self.client.post(url, json=config).status_code, 200)
        self.assertEqual(self.client.post("/payments", json=self.request).status_code, 422)
        self.assertEqual(self.attempts()[0]["status"], "FAILED")
        self.assertEqual(self.client.post("/payments", json=self.request).status_code, 201)
        self.client.post(url, json=config)
        self.configure(0)
        new_order = {**self.request, "order_id": str(uuid4())}
        self.assertEqual(self.client.post("/payments", json=new_order).status_code, 201)

    def test_zero_and_one_do_not_draw_random_values(self):
        with patch.object(self.service, "_random", side_effect=AssertionError("Unexpected draw")):
            for rate, expected_http, status in ((0, 201, "SUCCESS"), (1, 500, "FAILED")):
                with self.subTest(rate=rate):
                    self.configure(rate)
                    response = self.client.post("/payments", json={**self.request, "order_id": str(uuid4())})
                    self.assertEqual(response.status_code, expected_http)
                    self.assertEqual(response.json()["status"], status)

    def test_intermediate_probability_uses_strict_threshold(self):
        self.configure(0.8)
        with patch.object(self.service, "_random", side_effect=[0.799, 0.8, 0.9]) as draw:
            results = [self.client.post("/payments", json={**self.request, "order_id": str(uuid4())}) for _ in range(3)]
        self.assertEqual([r.status_code for r in results], [500, 201, 201])
        self.assertEqual(draw.call_count, 3)

    def test_failed_payment_has_contract_fields_and_is_committed(self):
        self.configure(1)
        response = self.client.post("/payments", json=self.request)
        self.assertEqual(response.status_code, 500)
        body = response.json()
        self.assertEqual(set(body), {"id", "order_id", "amount", "status", "processed_at"})
        self.assertEqual(body["order_id"], self.request["order_id"])
        self.assertEqual(body["amount"], "40.00")
        self.assertEqual(body["status"], "FAILED")
        UUID(body["id"])
        self.assertTrue(body["processed_at"].endswith("Z"))
        self.assertEqual(Payment.model_validate(body).model_dump(mode="json"), body)
        self.assertEqual(self.attempts(), [{key: value for key, value in body.items() if key != "amount"}])

    def test_repeated_failures_keep_distinct_attempts_and_one_association(self):
        self.configure(1)
        results = [self.client.post("/payments", json=self.request) for _ in range(3)]
        self.assertEqual([r.status_code for r in results], [500] * 3)
        self.assertEqual(len({r.json()["id"] for r in results}), 3)
        self.assertEqual(len(self.attempts()), 3)
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM payment_orders").fetchone()[0], 1)

    def test_failed_then_success_then_recovery_at_one_hundred_percent(self):
        self.configure(1)
        failed = self.client.post("/payments", json=self.request)
        self.configure(0)
        success = self.client.post("/payments", json=self.request)
        self.assertEqual(success.status_code, 201)
        self.assertNotEqual(failed.json()["id"], success.json()["id"])
        self.configure(1, 10)
        with patch.object(self.service, "_random", side_effect=AssertionError("Unexpected draw")):
            with patch.object(self.service.fault_configuration, "snapshot", side_effect=AssertionError("Unexpected snapshot")):
                recovered = self.client.post("/payments", json=self.request)
        self.assertEqual(recovered.status_code, 200)
        self.assertEqual(recovered.json(), success.json())
        self.assertEqual([r["status"] for r in self.attempts()], ["FAILED", "SUCCESS"])

    def test_other_amount_after_failure_is_conflict_without_random_draw(self):
        self.configure(1)
        self.client.post("/payments", json=self.request)
        self.configure(0.8)
        with patch.object(self.service, "_random", side_effect=AssertionError("Unexpected draw")):
            response = self.client.post("/payments", json={**self.request, "amount": "41.00"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(len(self.attempts()), 1)

    def test_failed_attempt_write_error_remains_technical(self):
        self.configure(1)
        with patch.object(self.service.repository, "save_attempt", side_effect=sqlite3.OperationalError("private detail")) as save:
            with self.assertLogs("controller.payments_controller", level="ERROR"):
                response = self.client.post("/payments", json=self.request)
        self.assertEqual(save.call_args.args[0].status, PaymentStatus.FAILED)
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), {"detail": "Payment storage unavailable"})
        self.assertEqual(self.attempts(), [])

    def test_delay_configuration_is_applied(self):
        self.configure(0, 10)
        with patch.object(self.service, "_sleep", new_callable=AsyncMock) as sleep:
            response = self.client.post("/payments", json=self.request)
        self.assertEqual(response.status_code, 201)
        sleep.assert_awaited_once_with(10)

    def test_openapi_describes_both_500_response_shapes(self):
        spec = self.client.get("/openapi.json").json()
        schemas = spec["paths"]["/payments"]["post"]["responses"]["500"]["content"]["application/json"]["schema"]["oneOf"]
        self.assertIn({"$ref": "#/components/schemas/Payment"}, schemas)
        self.assertTrue(any("detail" in schema.get("required", []) for schema in schemas))


class RandomSourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_random_source_can_be_injected(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = PaymentsRepository(Path(directory) / "payments.db")
            await asyncio.to_thread(repository.initialize)
            draw = Mock(return_value=0.25)
            service = PaymentsService(repository, random_source=draw)
            service.fault_configuration.replace(FaultConfiguration(error_rate=0.5, delay_seconds=0))
            result, created = await service.process(PaymentCreate(order_id=uuid4(), amount="40.00"))
            self.assertTrue(created)
            self.assertEqual(result.status, PaymentStatus.FAILED)
            draw.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
