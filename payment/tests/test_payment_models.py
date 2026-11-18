import json
import re
import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError

from model.payment import Payment, PaymentCreate, PaymentStatus


ORDER_ID = "2eea88a3-0546-4507-bfd8-937410f94975"
PAYMENT_ID = "e661f2c1-e20b-47ce-b75f-cebef65bbdf8"
REQUEST = {"order_id": ORDER_ID, "amount": "40.00"}
RESULT = {
    "id": PAYMENT_ID,
    **REQUEST,
    "status": "SUCCESS",
    "processed_at": "2026-11-17T15:30:00Z",
}


class PaymentModelTests(unittest.TestCase):
    def test_valid_request_preserves_amount(self):
        model = PaymentCreate.model_validate(REQUEST)
        self.assertEqual(model.order_id, UUID(ORDER_ID))
        self.assertEqual(model.amount, "40.00")
        self.assertEqual(model.model_dump(mode="json"), REQUEST)

    def test_valid_amounts_in_both_models(self):
        for amount in ("0.01", "10.00", "40.50", "1000000000000000000000000000000.00"):
            for model, payload in ((PaymentCreate, REQUEST), (Payment, RESULT)):
                with self.subTest(amount=amount, model=model.__name__):
                    instance = model.model_validate({**payload, "amount": amount})
                    self.assertEqual(instance.model_dump(mode="json")["amount"], amount)

    def test_invalid_amounts_in_both_models(self):
        amounts = (
            40, 40.0, True, False, Decimal("40.00"), None, b"40.00",
            "40", "40.0", "40.000", "0.00", "-1.00", "+1.00", "01.00",
            "1,00", "1e2", "NaN", "Infinity", "", " 40.00", "40.00 ",
            "40.00\n", "40.00\r\n", "40.\n00", "４０.００", "٤٠.٠٠",
        )
        for amount in amounts:
            for model, payload in ((PaymentCreate, REQUEST), (Payment, RESULT)):
                with self.subTest(amount=amount, model=model.__name__):
                    with self.assertRaises(ValidationError):
                        model.model_validate({**payload, "amount": amount})

    def test_json_numbers_are_not_coerced_to_amount_strings(self):
        for amount in (40, 40.0, True):
            with self.subTest(amount=amount), self.assertRaises(ValidationError):
                PaymentCreate.model_validate_json(json.dumps({**REQUEST, "amount": amount}))

    def test_uuid_objects_and_canonical_serialization(self):
        model = Payment.model_validate({
            **RESULT, "id": UUID(PAYMENT_ID), "order_id": UUID(ORDER_ID),
        })
        self.assertEqual(model.model_dump(mode="json"), RESULT)
        model = PaymentCreate.model_validate({**REQUEST, "order_id": ORDER_ID.upper()})
        self.assertEqual(model.model_dump(mode="json")["order_id"], ORDER_ID)

    def test_invalid_identifiers(self):
        for model, payload, fields in (
            (PaymentCreate, REQUEST, ("order_id",)),
            (Payment, RESULT, ("id", "order_id")),
        ):
            for field in fields:
                for value in ("invalid", "", 1, True):
                    with self.subTest(model=model.__name__, field=field, value=value):
                        with self.assertRaises(ValidationError):
                            model.model_validate({**payload, field: value})

    def test_all_fields_are_required_and_not_nullable(self):
        for model, payload in ((PaymentCreate, REQUEST), (Payment, RESULT)):
            for field in payload:
                for case in ("missing", "null"):
                    invalid = dict(payload)
                    if case == "missing":
                        del invalid[field]
                    else:
                        invalid[field] = None
                    with self.subTest(model=model.__name__, field=field, case=case):
                        with self.assertRaises(ValidationError):
                            model.model_validate(invalid)

    def test_extra_fields_are_rejected(self):
        for model, payload in ((PaymentCreate, REQUEST), (Payment, RESULT)):
            with self.subTest(model=model.__name__), self.assertRaises(ValidationError):
                model.model_validate({**payload, "email": "customer@example.com"})

    def test_valid_statuses(self):
        for status in ("SUCCESS", "FAILED", PaymentStatus.SUCCESS, PaymentStatus.FAILED):
            with self.subTest(status=status):
                model = Payment.model_validate({**RESULT, "status": status})
                self.assertIsInstance(model.status, PaymentStatus)
                expected = status.value if isinstance(status, PaymentStatus) else status
                self.assertEqual(model.model_dump(mode="json")["status"], expected)

    def test_invalid_statuses(self):
        for status in ("PENDING", "success", "failed", " SUCCESS ", "", 1, True):
            with self.subTest(status=status), self.assertRaises(ValidationError):
                Payment.model_validate({**RESULT, "status": status})

    def test_timestamps_normalize_to_utc_and_preserve_microseconds(self):
        cases = (
            ("2026-11-17T15:30:00Z", "2026-11-17T15:30:00Z"),
            ("2026-11-17T16:30:00+01:00", "2026-11-17T15:30:00Z"),
            ("2026-11-17T10:00:00.123456-05:30", "2026-11-17T15:30:00.123456Z"),
            (datetime(2026, 11, 17, 15, 30, tzinfo=timezone.utc), "2026-11-17T15:30:00Z"),
            (datetime(2026, 11, 17, 16, 30, 0, 123456, tzinfo=timezone(timedelta(hours=1))), "2026-11-17T15:30:00.123456Z"),
        )
        for timestamp, expected in cases:
            with self.subTest(timestamp=timestamp):
                model = Payment.model_validate({**RESULT, "processed_at": timestamp})
                self.assertEqual(model.processed_at.utcoffset(), timedelta(0))
                self.assertEqual(model.model_dump(mode="json")["processed_at"], expected)

    def test_invalid_timestamps(self):
        cases = (
            "2026-11-17", date(2026, 11, 17), datetime(2026, 11, 17, 15, 30),
            "2026-11-17T15:30:00", "2026-11-17 15:30:00Z", "2026-02-30T15:30:00Z",
            "2026-11-17T25:30:00Z", "invalid", 1794929400, 1794929400.0,
            "1794929400", True, b"2026-11-17T15:30:00Z",
        )
        for timestamp in cases:
            with self.subTest(timestamp=timestamp), self.assertRaises(ValidationError):
                Payment.model_validate({**RESULT, "processed_at": timestamp})

    def test_payment_json_round_trip(self):
        for status in ("SUCCESS", "FAILED"):
            payload = {**RESULT, "status": status}
            with self.subTest(status=status):
                model = Payment.model_validate_json(json.dumps(payload))
                self.assertEqual(json.loads(model.model_dump_json()), payload)
                self.assertEqual(Payment.model_validate_json(model.model_dump_json()), model)

    def test_contract_examples(self):
        contract = Path(__file__).resolve().parents[2] / "docs" / "payment-api-contract.md"
        examples = [json.loads(body) for body in re.findall(
            r"```json\s*\n(.*?)\n```", contract.read_text(encoding="utf-8"), re.S,
        )]
        requests = [payload for payload in examples if set(payload) == {"order_id", "amount"}]
        payments = [payload for payload in examples if "processed_at" in payload]
        self.assertEqual(len(requests), 1)
        self.assertEqual({payload["status"] for payload in payments}, {"SUCCESS", "FAILED"})
        cases = [(PaymentCreate, payload) for payload in requests]
        cases.extend((Payment, payload) for payload in payments)
        for model, payload in cases:
            with self.subTest(model=model.__name__, payload=payload):
                self.assertEqual(model.model_validate(payload).model_dump(mode="json"), payload)


if __name__ == "__main__":
    unittest.main()
