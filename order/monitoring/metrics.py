
from prometheus_client import Counter, Gauge, Histogram


# ==========================================
# ORDER - METRICAS EXISTENTES
# ==========================================

orders_initiated_total = Counter(
    "orders_initiated",
    "Total number of initiated orders",
    ["status"],
)

order_requests_total = Counter(
    "order_requests_total",
    "Total HTTP requests received by the Order service",
    ["method", "endpoint", "http_status"],
)

order_request_duration_seconds = Histogram(
    "order_request_duration_seconds",
    "HTTP request duration in seconds",
    ["endpoint"],
)


# ==========================================
# CIRCUIT BREAKER - METRICAS EXISTENTES
# ==========================================

circuit_breaker_state = Gauge(
    "circuit_breaker_state",
    "Current Circuit Breaker state: "
    "0=CLOSED, 1=OPEN, 2=HALF_OPEN",
)

circuit_breaker_fallbacks_total = Counter(
    "circuit_breaker_fallbacks_total",
    "Total Payment requests blocked by "
    "the Circuit Breaker",
)

payment_client_requests_total = Counter(
    "payment_client_requests_total",
    "Actual HTTP requests sent from Order to Payment",
    ["status"],
)


# ==========================================
# SAGA ORCHESTRATION - PARTE II, FASE 2
# ==========================================

saga_transactions_initiated_total = Counter(
    "saga_transactions_initiated_total",
    "Total number of Saga transactions initiated",
)

saga_transactions_success_total = Counter(
    "saga_transactions_success_total",
    "Total number of Saga transactions "
    "successfully completed",
)

saga_transactions_aborted_total = Counter(
    "saga_transactions_aborted_total",
    "Total number of Saga transactions aborted",
)

saga_compensations_executed_total = Counter(
    "saga_compensations_executed_total",
    "Total number of Saga compensation "
    "attempts by outcome",
    ["outcome"],
)

saga_duration_seconds = Histogram(
    "saga_duration_seconds",
    "Time from Saga creation to confirmation or completed compensation",
    ["outcome"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300, 900),
)

# Inicializar os resultados possiveis para
# aparecerem no endpoint /metrics mesmo
# antes de existirem compensacoes.

saga_compensations_executed_total.labels(
    outcome="success"
)

saga_compensations_executed_total.labels(
    outcome="failed"
)
