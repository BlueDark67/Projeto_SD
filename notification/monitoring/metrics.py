from prometheus_client import Counter, Histogram


notifications_processed_total = Counter(
    "notifications_processed_total",
    "Total notifications processed",
    ["status"],
)

notification_processing_duration_seconds = Histogram(
    "notification_processing_duration_seconds",
    "Notification processing duration in seconds",
)