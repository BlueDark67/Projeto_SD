import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from prometheus_client import REGISTRY

from services.notification_service import send_notification


ORDER_ID = "2eea88a3-0546-4507-bfd8-937410f94975"
EMAIL = "integration@example.com"


def sample(name, labels=None):
    return REGISTRY.get_sample_value(name, labels or {}) or 0


class NotificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_success_return_log_metrics_and_duration(self):
        sent = sample("notifications_processed_total", {"status": "SENT"})
        failed = sample("notifications_processed_total", {"status": "FAILED"})
        count = sample("notification_processing_duration_seconds_count")
        total = sample("notification_processing_duration_seconds_sum")
        sleeper = AsyncMock()
        original_sleep = asyncio.sleep
        with patch("services.notification_service.asyncio", SimpleNamespace(sleep=sleeper)):
            self.assertIs(asyncio.sleep, original_sleep)
            with patch("services.notification_service.perf_counter", side_effect=[10, 10.125]):
                with self.assertLogs("services.notification_service", level="INFO") as logs:
                    result = await send_notification(ORDER_ID, EMAIL)
        self.assertEqual(result, {"order_id": ORDER_ID, "email": EMAIL, "status": "SENT"})
        self.assertTrue(any(ORDER_ID in line and "status=SENT" in line for line in logs.output))
        sleeper.assert_awaited_once_with(0.1)
        self.assertEqual(sample("notifications_processed_total", {"status": "SENT"}) - sent, 1)
        self.assertEqual(sample("notifications_processed_total", {"status": "FAILED"}) - failed, 0)
        self.assertEqual(sample("notification_processing_duration_seconds_count") - count, 1)
        self.assertAlmostEqual(sample("notification_processing_duration_seconds_sum") - total, 0.125)

    async def test_failure_propagates_logs_and_observes_duration(self):
        sent = sample("notifications_processed_total", {"status": "SENT"})
        failed = sample("notifications_processed_total", {"status": "FAILED"})
        count = sample("notification_processing_duration_seconds_count")
        total = sample("notification_processing_duration_seconds_sum")
        sleeper = AsyncMock(side_effect=RuntimeError("Simulated sending failure"))
        with patch("services.notification_service.asyncio", SimpleNamespace(sleep=sleeper)):
            with patch("services.notification_service.perf_counter", side_effect=[20, 20.25]):
                with self.assertLogs("services.notification_service", level="ERROR") as logs:
                    with self.assertRaisesRegex(RuntimeError, "Simulated sending failure"):
                        await send_notification(ORDER_ID, EMAIL)
        self.assertTrue(any(ORDER_ID in line and "status=FAILED" in line for line in logs.output))
        sleeper.assert_awaited_once_with(0.1)
        self.assertEqual(sample("notifications_processed_total", {"status": "SENT"}) - sent, 0)
        self.assertEqual(sample("notifications_processed_total", {"status": "FAILED"}) - failed, 1)
        self.assertEqual(sample("notification_processing_duration_seconds_count") - count, 1)
        self.assertAlmostEqual(sample("notification_processing_duration_seconds_sum") - total, 0.25)


if __name__ == "__main__":
    unittest.main()
