import json
import unittest

from pydantic import ValidationError

from model.order_created import OrderCreated


PAYLOAD = {
    "type": "OrderCreated",
    "order_id": "2eea88a3-0546-4507-bfd8-937410f94975",
    "email": "integration@example.com",
}


class OrderCreatedTests(unittest.TestCase):
    def test_valid_event_preserves_identifiers_and_email(self):
        event = OrderCreated.model_validate_json(json.dumps(PAYLOAD))
        self.assertEqual(event.model_dump(), PAYLOAD)

    def test_invalid_json_is_rejected(self):
        for body in ("{", "not json", "[]", "null"):
            with self.subTest(body=body), self.assertRaises(ValidationError):
                OrderCreated.model_validate_json(body)

    def test_missing_fields_are_rejected(self):
        for field in PAYLOAD:
            payload = dict(PAYLOAD)
            del payload[field]
            with self.subTest(field=field), self.assertRaises(ValidationError):
                OrderCreated.model_validate(payload)

    def test_empty_or_null_fields_are_rejected(self):
        for field in PAYLOAD:
            for value in ("", None):
                with self.subTest(field=field, value=value), self.assertRaises(ValidationError):
                    OrderCreated.model_validate({**PAYLOAD, field: value})

    def test_other_event_type_is_rejected(self):
        with self.assertRaises(ValidationError):
            OrderCreated.model_validate({**PAYLOAD, "type": "PaymentFailed"})

    def test_existing_nonempty_string_rules_are_preserved(self):
        event = OrderCreated.model_validate({**PAYLOAD, "order_id": "123", "email": "existing-address"})
        self.assertEqual(event.order_id, "123")
        self.assertEqual(event.email, "existing-address")


if __name__ == "__main__":
    unittest.main()
