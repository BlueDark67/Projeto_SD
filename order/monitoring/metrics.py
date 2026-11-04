
from prometheus_client import Counter

orders_initiated_total = Counter(
    "orders_initiated",
    "Total number of initiated orders",
    ["status"]
)
