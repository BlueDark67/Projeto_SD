import http from 'k6/http';
import { loadEventId, prepareLoad } from './stock.js';
import { check, sleep } from 'k6';
import exec from 'k6/execution';
import { Counter, Trend } from 'k6/metrics';
import { ORDER_URL, PAYMENT_URL, HEADERS, NORMAL, randomInt, readJson, log, configureFaults } from './common.js';

function positiveInt(name, fallback) {
  const value = Number(__ENV[name] || fallback);

  if (!Number.isInteger(value) || value <= 0) {
    throw new Error(`${name} tem de ser um inteiro positivo`);
  }

  return value;
}

// Parte II, Fase 1: circuit breaker entre Order e Payment
// =====================================================================
//
// Carga constante de RATE POST /orders por segundo, com degradacao do
// Payment a meio do teste durante 2 minutos e reposicao no fim:
//
//   baseline  -> Payment normal
//   transition -> compras em curso no instante da injecao
//   degraded  -> FAULT_MODE=latency (10 s) ou FAULT_MODE=errors (80% HTTP 500)
//   recovery  -> Payment reposto, margem para HALF-OPEN -> CLOSED
//   recovered -> compras novamente confirmadas
//
// A carga vai direta ao Order: o rate limiter do API Gateway (limite por
// IP) rejeitaria quase toda a carga, que vem de um unico IP.

const FAULTS = {
  latency: { error_rate: 0, delay_seconds: 10 },
  errors: { error_rate: 0.8, delay_seconds: 0 },
};
const FAULT_MODE = __ENV.FAULT_MODE || 'latency';

if (!FAULTS[FAULT_MODE]) {
  throw new Error(`FAULT_MODE invalido: "${FAULT_MODE}" (usar latency ou errors)`);
}

const RATE = positiveInt('RATE', 50);
const BASELINE_S = positiveInt('BASELINE_SECONDS', 60);
// Manter os 50 pedidos/s entre a medicao de referencia e a injecao.
// As compras iniciadas aqui podem chegar ao Payment ja com a falha ativa.
const TRANSITION_S = 1;
const FAULT_START_S = BASELINE_S + TRANSITION_S;
const DEGRADED_S = positiveInt('DEGRADED_SECONDS', 120);
const RECOVERY_S = positiveInt('RECOVERY_SECONDS', 30);
const RECOVERED_S = positiveInt('RECOVERED_SECONDS', 60);
const TOTAL_S = FAULT_START_S + DEGRADED_S + RECOVERY_S + RECOVERED_S;
const PHASES = ['baseline', 'transition', 'degraded', 'recovery', 'recovered'];

const FALLBACK_ERROR = 'Payment system unavailable, try again later';
const UNKNOWN_ERROR = 'Payment result unknown';

// Um contador por tipo de resposta do Order.
const outcomes = {
  confirmed: new Counter('orders_confirmed'), // 201 CONFIRMED
  fallback: new Counter('orders_fallback'), // 503, circuito OPEN
  unknown: new Counter('orders_payment_unknown'), // 503, Payment falhou
  rejected: new Counter('orders_payment_rejected'), // 502, recusa persistida
  unexpected: new Counter('orders_unexpected'), // qualquer outra resposta
};
const fallbackDuration = new Trend('orders_fallback_duration', true);
const stockFailures = new Counter('orders_insufficient_stock');
const transportFailures = new Counter('orders_transport_failures');
const faultStatuses = FAULT_MODE === 'errors'
  ? http.expectedStatuses(201, 502, 503)
  : http.expectedStatuses(201, 503);

export function circuitOptions(start = 0) {
  const scenarios = {};
  const thresholds = {};
  scenarios.cb_orders = {
    executor: 'constant-arrival-rate',
    exec: 'createOrder',
    startTime: `${start}s`,
    rate: RATE,
    timeUnit: '1s',
    duration: `${TOTAL_S}s`,
    // Antes de o circuito abrir, cada compra pode demorar varios segundos.
    preAllocatedVUs: RATE * 10,
    maxVUs: RATE * 20,
    gracefulStop: '30s',
    tags: { suite: 'resilience' },
  };

  scenarios.cb_chaos = {
    executor: 'per-vu-iterations',
    exec: 'degradePayment',
    startTime: `${start + FAULT_START_S}s`,
    vus: 1,
    iterations: 1,
    maxDuration: `${DEGRADED_S + 30}s`,
    tags: { suite: 'resilience' },
  };

  // As sub-metricas por fase so aparecem no resumo quando tem um threshold.
  Object.assign(thresholds, {
    // A carga constante foi realmente mantida.
    'dropped_iterations{scenario:cb_orders}': ['count==0'],
    orders_unexpected: ['count==0'],

    // Referencia e recuperacao: compras confirmadas.
    'checks{phase:baseline}': ['rate>0.99'],
    'checks{phase:recovered}': ['rate>0.99'],

    // Degradacao: o circuito abre e passa a falhar depressa.
    'orders_fallback{phase:degraded}': ['count>0'],
    'orders_fallback_duration{phase:degraded}': ['p(95)<1000'],

    // Recuperacao autonoma: sem fallbacks depois da margem.
    'orders_fallback{phase:recovered}': ['count==0'],
  });

  const latencyLimits = {
    baseline: 'p(95)<2000',
    transition: 'max>=0', // pedidos em curso no inicio da falha
    degraded: 'med<1000',
    recovery: 'max>=0', // apenas informativo
    recovered: 'p(95)<2000',
  };

  for (const phase of PHASES) {
    thresholds[`http_req_duration{phase:${phase}}`] = [latencyLimits[phase]];

    for (const name of ['orders_confirmed', 'orders_fallback', 'orders_payment_unknown', 'orders_payment_rejected']) {
      const key = `${name}{phase:${phase}}`;
      thresholds[key] = thresholds[key] || ['count>=0'];
    }
  }
  return { scenarios, thresholds };
}

export const options = circuitOptions();

function postOrder(tags, injectingFault = false) {
  return http.post(
    `${ORDER_URL}/orders`,
    JSON.stringify({
      event_id: loadEventId(),
      quantity: randomInt(1, 4),
      email: `k6_${randomInt(1, 100000)}@ticketmei.pt`,
    }),
    // Os VUs podem ficar inativos durante a abertura do circuito. Evitar
    // reutilizar uma ligação expirada sem repetir uma compra de resultado incerto.
    {
      headers: { ...HEADERS, Connection: 'close' }, tags, timeout: '30s',
      ...(injectingFault ? { responseCallback: faultStatuses } : {}),
    }
  );
}

export function setup() {
  prepareLoad();
  if (!configureFaults(NORMAL)) {
    exec.test.abort(`Nao foi possivel repor o Payment em ${PAYMENT_URL}`);
  }

  // Esperar que o circuito esteja CLOSED (ex.: depois de um ensaio anterior).
  for (let attempt = 0; attempt < 10; attempt++) {
    const response = postOrder({ type: 'preflight' });

    if (response.status === 201) {
      log(
        `Resiliencia: ${RATE} pedidos/s, ` +
        `perfil "${FAULT_MODE}", ` +
        `fases ${BASELINE_S}/${TRANSITION_S}/${DEGRADED_S}/${RECOVERY_S}/${RECOVERED_S} s`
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
  if (elapsed < FAULT_START_S) return 'transition';
  if (elapsed < FAULT_START_S + DEGRADED_S) return 'degraded';
  if (elapsed < FAULT_START_S + DEGRADED_S + RECOVERY_S) return 'recovery';

  return 'recovered';
}

function verifiedRejection(body) {
  if (body.error !== 'Payment rejected' || body.status !== 'FAILED' || !body.order_id) {
    return false;
  }
  const id = body.order_id;
  const [order, payment] = http.batch([
    ['GET', `${ORDER_URL}/orders/${id}`, null, { timeout: '5s' }],
    ['GET', `${PAYMENT_URL}/payments/orders/${id}`, null, { timeout: '5s' }],
  ]);
  const stored = readJson(order);
  const charge = readJson(payment);
  return order.status === 200 && payment.status === 200 &&
    stored.order_id === id && stored.status === 'FAILED' &&
    charge.order_id === id && charge.status === 'FAILED' &&
    charge.payment?.order_id === id && charge.payment.status === 'FAILED' &&
    Number(charge.payment.amount) === Number(stored.total_amount);
}

export function createOrder() {
  const phase = currentPhase();
  const faultWindow = phase === 'transition' || phase === 'degraded' || phase === 'recovery';
  const response = postOrder({ type: 'order', phase }, faultWindow);

  if (response.status === 429) {
    exec.test.abort(
      'HTTP 429: ORDER_URL tem de apontar para o Order, nao para o API Gateway'
    );
  }

  const body = readJson(response);
  let outcome = 'unexpected';

  if (response.status === 201 && body.status === 'CONFIRMED') {
    outcome = 'confirmed';
  } else if (faultWindow && FAULT_MODE === 'errors' && response.status === 502 &&
             verifiedRejection(body)) {
    outcome = 'rejected';
  } else if (response.status === 503 && body.error === FALLBACK_ERROR) {
    outcome = 'fallback';
    fallbackDuration.add(response.timings.duration, { phase });
  } else if (response.status === 503 && body.error === UNKNOWN_ERROR) {
    outcome = 'unknown';
  } else if (!response.status) {
    log(`Falha de transporte em POST /orders: phase=${phase} vu=${__VU} iter=${__ITER} code=${response.error_code} error=${response.error}`);
  } else if (__ITER === 0) {
    log(`Resposta inesperada: HTTP ${response.status} ${response.body}`);
  }

  outcomes[outcome].add(1, { phase });
  stockFailures.add(Number(response.status === 409 && body.error === 'Insufficient stock'), { phase });
  transportFailures.add(Number(!response.status), { phase });

  // Um 502 sem recusa confirmada nas duas APIs continua a falhar orders_unexpected.
  if (faultWindow) {
    check(response, {
      'confirmed or known payment failure during transition/fault/recovery': () => outcome !== 'unexpected',
    }, { phase });
  } else {
    check(response, { 'order confirmed (201 CONFIRMED)': () => outcome === 'confirmed' }, { phase });
  }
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
    throw new Error('Falha ao repor o Payment. Repor manualmente error_rate=0 e delay_seconds=0.');
  }
}
