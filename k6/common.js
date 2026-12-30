import http from 'k6/http';
import { check, sleep } from 'k6';

const BASE_URL = __ENV.BASE_URL || 'http://api-gateway:8000';
const ORDER_URL = __ENV.ORDER_URL || 'http://order:8002';
const PAYMENT_URL = __ENV.PAYMENT_URL || 'http://payment:8004';

const HEADERS = {
  'Content-Type': 'application/json',
};

function randomInt(min, max) {
  return Math.floor(
    Math.random() * (max - min + 1)
  ) + min;
}

function readJson(response) {
  try {
    return response.json() || {};
  } catch (_) {
    return {};
  }
}

function log(message) {
  console.log(`[${new Date().toISOString()}] ${message}`);
}

// Fracao de pedidos com erro propositado (4xx), para demonstrar
// o painel "Taxa de erros HTTP".
const ERROR_RATIO =
  __ENV.ERROR_RATIO !== undefined
    ? Number(__ENV.ERROR_RATIO)
    : 0.05;

// Pedido com erro esperado.
function expectedError(method, url, body, status, checkName) {
  const res = http.request(method, url, body, {
    headers: HEADERS,
    tags: {
      type: 'error',
    },
    responseCallback: http.expectedStatuses(status),
  });

  check(
    res,
    {
      [checkName]: (r) => r.status === status,
    },
    {
      type: 'error',
    }
  );
}

const NORMAL = { error_rate: 0, delay_seconds: 0 };
function configureFaults(configuration, declines = 0) {
  // Só a reposição é idempotente. Repetir a injeção reiniciaria as recusas.
  if (applyFaults(configuration, declines)) return true;
  if (declines || configuration.error_rate || configuration.delay_seconds) return false;
  sleep(1);
  return applyFaults(configuration, 0);
}

function applyFaults(configuration, declines) {
  const response = http.post(
    `${PAYMENT_URL}/payments/configure-faults?declines=${declines}`,
    JSON.stringify(configuration),
    { headers: HEADERS, tags: { type: 'admin' }, timeout: '10s' }
  );
  const applied = readJson(response);

  return (
    response.status === 200 &&
    applied.error_rate === configuration.error_rate &&
    applied.delay_seconds === configuration.delay_seconds
  );
}

export { BASE_URL, ORDER_URL, PAYMENT_URL, HEADERS, ERROR_RATIO, NORMAL,
  randomInt, readJson, log, expectedError, configureFaults };

export function part1Options(name, scenario, thresholds) {
  return {
    scenarios: { [name]: { ...scenario, tags: { suite: 'part1' } } },
    thresholds: { ...thresholds, 'http_req_failed{suite:part1}': ['rate<0.01'] },
  };
}
