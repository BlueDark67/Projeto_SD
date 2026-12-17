import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from main import create_app


class PaymentsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "nested" / "payments.db"
        self.app = create_app(self.path)
        self.client = self.enterContext(TestClient(self.app))
        self.request = {"order_id": str(uuid4()), "amount": "40.00"}
        self.repository = self.app.state.payments_service.repository

    def rows(self, table):
        with closing(sqlite3.connect(self.path)) as connection:
            connection.row_factory = sqlite3.Row
            return [dict(row) for row in connection.execute(f"SELECT * FROM {table}")]

    def test_success_is_committed_before_response(self):
        response = self.client.post("/payments", json=self.request)
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertEqual(set(body), {"id", "order_id", "amount", "status", "processed_at"})
        UUID(body["id"])
        self.assertEqual(body["order_id"], self.request["order_id"])
        self.assertEqual(body["amount"], "40.00")
        self.assertEqual(body["status"], "SUCCESS")
        self.assertTrue(body["processed_at"].endswith("Z"))
        self.assertEqual(datetime.fromisoformat(body["processed_at"]).utcoffset(), timedelta(0))
        self.assertEqual(self.rows("payment_orders"), [self.request])
        self.assertEqual(self.rows("payment_attempts"), [{
            key: value for key, value in body.items() if key != "amount"
        }])

    def test_sequential_retry_returns_original_payment(self):
        first = self.client.post("/payments", json=self.request)
        for _ in range(2):
            repeated = self.client.post("/payments", json=self.request)
            self.assertEqual(repeated.status_code, 200)
            self.assertEqual(repeated.json(), first.json())
        self.assertEqual(len(self.rows("payment_attempts")), 1)

    def test_conflicting_amount_keeps_data_unchanged(self):
        self.client.post("/payments", json=self.request)
        before = self.rows("payment_attempts")
        response = self.client.post("/payments", json={**self.request, "amount": "41.00"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"detail": {
            "code": "PAYMENT_AMOUNT_CONFLICT",
            "message": "A different amount is already associated with this order_id",
        }})
        self.assertEqual(self.rows("payment_orders"), [self.request])
        self.assertEqual(self.rows("payment_attempts"), before)

    def test_invalid_requests_make_no_writes(self):
        cases = (
            {}, {"order_id": self.request["order_id"]},
            {**self.request, "order_id": "invalid"},
            {**self.request, "amount": 40}, {**self.request, "amount": "0.00"},
            {**self.request, "amount": "40.00\n"},
            {**self.request, "email": "user@example.com"},
        )
        for payload in cases:
            with self.subTest(payload=payload):
                response = self.client.post("/payments", json=payload)
                self.assertEqual(response.status_code, 422)
                self.assertIsInstance(response.json()["detail"], list)
        self.assertEqual(self.rows("payment_orders"), [])
        self.assertEqual(self.rows("payment_attempts"), [])

    def test_new_application_recovers_persisted_success(self):
        original = self.client.post("/payments", json=self.request).json()
        with TestClient(create_app(self.path)) as other_client:
            response = other_client.post("/payments", json=self.request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), original)
        self.assertEqual(len(self.rows("payment_attempts")), 1)

    def test_write_error_does_not_return_success_and_retry_recovers(self):
        with patch.object(self.repository, "save_attempt", side_effect=sqlite3.OperationalError("private detail")):
            with self.assertLogs("controller.payments_controller", level="ERROR"):
                response = self.client.post("/payments", json=self.request)
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), {"detail": "Payment storage unavailable"})
        self.assertEqual(self.rows("payment_attempts"), [])
        self.assertEqual(self.rows("payment_orders"), [self.request])
        self.assertEqual(self.client.post("/payments", json=self.request).status_code, 201)

    def test_failed_commit_rolls_back_attempt(self):
        self.repository.associate_order(UUID(self.request["order_id"]), self.request["amount"])
        with self.repository._connection() as connection:
            # A deferred FK violation fails at commit rather than at INSERT.
            connection.execute("CREATE TABLE commit_check (order_id TEXT REFERENCES payment_orders(order_id) DEFERRABLE INITIALLY DEFERRED)")
            with self.assertRaises(sqlite3.IntegrityError):
                with self.repository._transaction(connection):
                    connection.execute("INSERT INTO payment_attempts VALUES (?, ?, 'SUCCESS', ?)",
                                       (str(uuid4()), self.request["order_id"], "2026-11-17T15:30:00Z"))
                    connection.execute("INSERT INTO commit_check VALUES (?)", (str(uuid4()),))
        self.assertEqual(self.rows("payment_attempts"), [])

    def test_storage_errors_at_other_operations_return_500(self):
        for operation in ("associate_order", "get_success"):
            with self.subTest(operation=operation):
                with patch.object(self.repository, operation, side_effect=OSError("private detail")):
                    with self.assertLogs("controller.payments_controller", level="ERROR"):
                        response = self.client.post("/payments", json=self.request)
                self.assertEqual(response.status_code, 500)
                self.assertEqual(response.json(), {"detail": "Payment storage unavailable"})
        self.assertEqual(self.rows("payment_attempts"), [])

    def test_database_configuration(self):
        with self.repository._connection() as connection:
            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(connection.execute("PRAGMA synchronous").fetchone()[0], 1)
            self.assertEqual(connection.execute("PRAGMA busy_timeout").fetchone()[0], 5000)

    def test_database_rejects_second_success_invalid_status_and_missing_order(self):
        self.client.post("/payments", json=self.request)
        cases = ((self.request["order_id"], "SUCCESS"),
                 (self.request["order_id"], "PENDING"), (str(uuid4()), "FAILED"))
        for order_id, status in cases:
            with self.subTest(order_id=order_id, status=status):
                with self.repository._connection() as connection:
                    with self.assertRaises(sqlite3.IntegrityError):
                        with self.repository._transaction(connection):
                            connection.execute("INSERT INTO payment_attempts VALUES (?, ?, ?, ?)",
                                               (str(uuid4()), order_id, status, "2026-11-17T15:30:00Z"))
        self.assertEqual(len(self.rows("payment_attempts")), 1)

    def test_duplicate_success_error_does_not_replace_original(self):
        first = self.client.post("/payments", json=self.request).json()
        with patch.object(self.repository, "get_success", return_value=None):
            with self.assertLogs("controller.payments_controller", level="ERROR"):
                response = self.client.post("/payments", json=self.request)
        self.assertEqual(response.status_code, 500)
        recovered = self.client.post("/payments", json=self.request)
        self.assertEqual(recovered.status_code, 200)
        self.assertEqual(recovered.json(), first)

    def test_startup_fails_for_unusable_database(self):
        with self.assertRaises(sqlite3.OperationalError):
            with TestClient(create_app(Path(self.temp.name))):
                self.fail("Startup should fail for a directory used as a database")

    def test_empty_and_memory_paths_are_rejected_at_startup(self):
        for path in ("", " ", ":memory:"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                with TestClient(create_app(path)):
                    self.fail("Startup should reject a non-persistent path")

    def test_path_configuration_precedence_and_lazy_creation(self):
        env_path = Path(self.temp.name) / "environment.db"
        explicit_path = Path(self.temp.name) / "explicit.db"
        with patch.dict("os.environ", {"PAYMENT_DATABASE_PATH": str(env_path)}):
            configured = create_app()
            self.assertFalse(env_path.exists())
            with TestClient(configured):
                self.assertTrue(env_path.exists())
            with TestClient(create_app(explicit_path)) as client:
                self.assertEqual(client.app.state.payments_service.repository.database_path, explicit_path)

    def test_existing_routes_and_openapi(self):
        self.assertEqual(self.client.get("/").json(), {"message": "TicketMEI Payment Service is running"})
        self.assertEqual(self.client.get("/docs").status_code, 200)
        spec = self.client.get("/openapi.json").json()
        self.assertEqual(set(spec["paths"]), {
            "/payments/orders/{order_id}/cancel",
            "/", "/payments", "/payments/configure-faults", "/payments/orders/{order_id}", "/metrics",
        })
        operation = spec["paths"]["/payments"]["post"]
        self.assertEqual(operation["tags"], ["Payments"])
        self.assertTrue({"200", "201", "409", "422", "500"} <= operation["responses"].keys())
        self.assertTrue({"Payment", "PaymentCreate", "PaymentStatus"} <= spec["components"]["schemas"].keys())
        self.assertEqual(self.client.post("/payments/configure-faults", json={}).status_code, 422)
        self.assertEqual(self.client.get("/metrics").status_code, 200)


if __name__ == "__main__":
    unittest.main()
