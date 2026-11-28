// Teste de carga da Parte II, Fase 1: circuit breaker entre Order e Payment.
//
// Carga constante de 50 POST /orders por segundo, com degradacao do Payment
// a meio do teste durante 2 minutos e reposicao do funcionamento normal.
//
//   baseline  -> Payment normal
//   degraded  -> FAULT_MODE=latency (10 s) ou FAULT_MODE=errors (80% HTTP 500)
//   recovery  -> Payment reposto, margem para HALF-OPEN -> CLOSED
//   recovered -> compras novamente confirmadas
import http from 'k6/http';
import { check, sleep } from 'k6';
import exec from 'k6/execution';
import { Counter, Trend } from 'k6/metrics';

// Direto ao Order: o rate limiter do API Gateway (limite por IP) rejeitaria
// quase toda a carga, que vem de um unico IP.
const ORDER_URL = __ENV.ORDER_URL || 'http://order:8002';
// Acesso administrativo ao Payment (nunca passa pelo Gateway).
const PAYMENT_URL = __ENV.PAYMENT_URL || 'http://payment:8004';

const NORMAL = { error_rate: 0, delay_seconds: 0 };
const FAULTS = {
  latency: { error_rate: 0, delay_seconds: 10 },
  errors: { error_rate: 0.8, delay_seconds: 0 },
};
const FAULT_MODE = __ENV.FAULT_MODE || 'latency';

if (!FAULTS[FAULT_MODE]) {
  throw new Error(`FAULT_MODE invalido: "${FAULT_MODE}" (usar latency ou errors)`);
}

function setting(name, fallback) {
  const value = Number(__ENV[name] || fallback);

  if (!Number.isInteger(value) || value <= 0) {
    throw new Error(`${name} tem de ser um inteiro positivo`);
  }

  return value;
}

const RATE = setting('RATE', 50);
const BASELINE_S = setting('BASELINE_SECONDS', 60);
const DEGRADED_S = setting('DEGRADED_SECONDS', 120);
const RECOVERY_S = setting('RECOVERY_SECONDS', 30);
const RECOVERED_S = setting('RECOVERED_SECONDS', 60);
const TOTAL_S = BASELINE_S + DEGRADED_S + RECOVERY_S + RECOVERED_S;

const PHASES = ['baseline', 'degraded', 'recovery', 'recovered'];

const FALLBACK_ERROR = 'Payment system unavailable, try again later';
const UNKNOWN_ERROR = 'Payment result unknown';

// Um contador por tipo de resposta do Order.
const outcomes = {
  confirmed: new Counter('orders_confirmed'), // 201 CONFIRMED
  fallback: new Counter('orders_fallback'), // 503, circuito OPEN
  unknown: new Counter('orders_payment_unknown'), // 503, Payment falhou
  unexpected: new Counter('orders_unexpected'), // qualquer outra resposta
};
const fallbackDuration = new Trend('orders_fallback_duration', true);

// As sub-metricas por fase so aparecem no resumo quando tem um threshold.
const thresholds = {
  // A carga constante foi realmente mantida.
  dropped_iterations: ['count==0'],
  orders_unexpected: ['count==0'],

  // Referencia e recuperacao: compras confirmadas.
  'checks{phase:baseline}': ['rate>0.99'],
  'checks{phase:recovered}': ['rate>0.99'],

  // Degradacao: o circuito abre e passa a falhar depressa.
  'orders_fallback{phase:degraded}': ['count>0'],
  'orders_fallback_duration{phase:degraded}': ['p(95)<1000'],

  // Recuperacao autonoma: sem fallbacks depois da margem.
  'orders_fallback{phase:recovered}': ['count==0'],
};

const latencyLimits = {
  baseline: 'p(95)<2000',
  degraded: 'med<1000',
  recovery: 'max>=0', // apenas informativo
  recovered: 'p(95)<2000',
};

for (const phase of PHASES) {
  thresholds[`http_req_duration{phase:${phase}}`] = [latencyLimits[phase]];

  for (const name of ['orders_confirmed', 'orders_fallback', 'orders_payment_unknown']) {
    const key = `${name}{phase:${phase}}`;
    thresholds[key] = thresholds[key] || ['count>=0'];
  }
}

export const options = {
  scenarios: {
    orders: {
      executor: 'constant-arrival-rate',
      exec: 'createOrder',
      rate: RATE,
      timeUnit: '1s',
      duration: `${TOTAL_S}s`,
      // Antes de o circuito abrir, cada compra pode demorar varios segundos.
      preAllocatedVUs: RATE * 10,
      maxVUs: RATE * 20,
      gracefulStop: '30s',
    },
    chaos: {
      executor: 'per-vu-iterations',
      exec: 'degradePayment',
      startTime: `${BASELINE_S}s`,
      vus: 1,
      iterations: 1,
      maxDuration: `${DEGRADED_S + 30}s`,
    },
  },
  thresholds,
};

const HEADERS = { 'Content-Type': 'application/json' };

function randomInt(min, max) {
  return Math.floor(Math.random() * (max - min + 1)) + min;
}

function readJson(response) {
  try {
    return response.json() || {};
  } catch (_) {
    return {};
  }
}

function postOrder(tags) {
  return http.post(
    `${ORDER_URL}/orders`,
    JSON.stringify({
      event_id: randomInt(1, 20),
      quantity: randomInt(1, 4),
      email: `k6_${randomInt(1, 100000)}@ticketmei.pt`,
    }),
    { headers: HEADERS, tags, timeout: '30s' }
  );
}

function configureFaults(configuration) {
  const response = http.post(
    `${PAYMENT_URL}/payments/configure-faults`,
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

function log(message) {
  console.log(`[${new Date().toISOString()}] ${message}`);
}

export function setup() {
  if (!configureFaults(NORMAL)) {
    exec.test.abort(`Nao foi possivel repor o Payment em ${PAYMENT_URL}`);
  }

  // Esperar que o circuito esteja CLOSED (ex.: depois de um ensaio anterior).
  for (let attempt = 0; attempt < 10; attempt++) {
    const response = postOrder({ type: 'preflight' });

    if (response.status === 201) {
      log(
        `Inicio: ${RATE} pedidos/s, perfil "${FAULT_MODE}", ` +
        `fases ${BASELINE_S}/${DEGRADED_S}/${RECOVERY_S}/${RECOVERED_S} s`
      );
      return;
    }

    log(`Preflight: HTTP ${response.status}; nova tentativa em 5 s`);
    sleep(5);
  }

  exec.test.abort('O sistema nao confirma compras antes do teste');
}

function currentPhase() {
  const elapsed = (Date.now() - exec.scenario.startTime) / 1000;

  if (elapsed < BASELINE_S) return 'baseline';
  if (elapsed < BASELINE_S + DEGRADED_S) return 'degraded';
  if (elapsed < BASELINE_S + DEGRADED_S + RECOVERY_S) return 'recovery';

  return 'recovered';
}

export function createOrder() {
  const phase = currentPhase();
  const response = postOrder({ type: 'order', phase });

  if (response.status === 429) {
    exec.test.abort(
      'HTTP 429: ORDER_URL tem de apontar para o Order, nao para o API Gateway'
    );
  }

  const body = readJson(response);
  let outcome = 'unexpected';

  if (response.status === 201 && body.status === 'CONFIRMED') {
    outcome = 'confirmed';
  } else if (response.status === 503 && body.error === FALLBACK_ERROR) {
    outcome = 'fallback';
    fallbackDuration.add(response.timings.duration, { phase });
  } else if (response.status === 503 && body.error === UNKNOWN_ERROR) {
    outcome = 'unknown';
  } else if (__ITER === 0) {
    log(`Resposta inesperada: HTTP ${response.status} ${response.body}`);
  }

  outcomes[outcome].add(1, { phase });

  check(
    response,
    { 'order confirmed (201 CONFIRMED)': () => outcome === 'confirmed' },
    { phase }
  );
}

export function degradePayment() {
  const fault = FAULTS[FAULT_MODE];

  if (!configureFaults(fault)) {
    exec.test.abort('Nao foi possivel aplicar a degradacao no Payment');
  }

  log(`DEGRADACAO aplicada: ${JSON.stringify(fault)}`);

  sleep(DEGRADED_S);

  if (!configureFaults(NORMAL)) {
    exec.test.abort('Nao foi possivel repor o Payment');
  }

  log('Payment REPOSTO ao funcionamento normal');
}

// Executa tambem quando o teste e abortado ou interrompido.
export function teardown() {
  if (!configureFaults(NORMAL)) {
    console.error('ATENCAO: repor manualmente o Payment (error_rate=0, delay_seconds=0)');
  }
}
