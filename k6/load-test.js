// Testes de carga do TicketMEI num unico script k6.
//
// SUITE escolhe o que corre (por omissao: all):
//   part1      -> cenarios da Parte I (eventos, compras, rate limiter, fila)
//   resilience -> Parte II, Fase 1: circuit breaker entre Order e Payment
//   all        -> part1 e depois resilience, em sequencia
//
// Os dois grupos nunca correm ao mesmo tempo: a degradacao do Payment
// faria falhar as compras da Parte I.
import http from 'k6/http';
import { check, sleep } from 'k6';
import exec from 'k6/execution';
import { Counter, Trend } from 'k6/metrics';

const SUITES = ['all', 'part1', 'resilience'];
const SUITE = __ENV.SUITE || 'all';

if (!SUITES.includes(SUITE)) {
  throw new Error(`SUITE invalido: "${SUITE}" (usar ${SUITES.join(', ')})`);
}

const RUN_PART1 = SUITE !== 'resilience';
const RUN_RESILIENCE = SUITE !== 'part1';

const BASE_URL = __ENV.BASE_URL || 'http://api-gateway:8000';

// Endereco direto do Order. Usado pelo queue_burst e pelo teste de
// resiliencia. Na Parte I, sem ORDER_URL o queue_burst nao corre.
const ORDER_URL = __ENV.ORDER_URL || (RUN_RESILIENCE ? 'http://order:8002' : '');

// Acesso administrativo ao Payment (nunca passa pelo Gateway).
const PAYMENT_URL = __ENV.PAYMENT_URL || 'http://payment:8004';

const HEADERS = {
  'Content-Type': 'application/json',
};

const scenarios = {};
const thresholds = {};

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

function positiveInt(name, fallback) {
  const value = Number(__ENV[name] || fallback);

  if (!Number.isInteger(value) || value <= 0) {
    throw new Error(`${name} tem de ser um inteiro positivo`);
  }

  return value;
}

// =====================================================================
// Parte I: eventos, compras, rate limiter e fila RabbitMQ
// =====================================================================

// Fracao de pedidos com erro propositado (4xx), para demonstrar
// o painel "Taxa de erros HTTP".
const ERROR_RATIO =
  __ENV.ERROR_RATIO !== undefined
    ? Number(__ENV.ERROR_RATIO)
    : 0.05;

const UNKNOWN_EVENT_ID = 999999;
const UNKNOWN_ORDER_ID = '00000000-0000-0000-0000-000000000000';

// Cenario orders: 1 consulta com erro em cada ERROR_EVERY.
const ERROR_EVERY =
  ERROR_RATIO > 0
    ? Math.round(1 / ERROR_RATIO)
    : 0;

// Fim do ultimo cenario da Parte I (queue_burst: 5m55s + 30s),
// com margem para os pedidos em curso terminarem.
const PART1_SECONDS = 400;

let lookups = 0;

if (RUN_PART1) {
  scenarios.events = {
    executor: 'ramping-vus',
    exec: 'events',
    stages: [
      { duration: '2m', target: 50 },
      { duration: '1m30s', target: 50 },
      { duration: '30s', target: 0 },
    ],
  };

  // Compras validas atraves do API Gateway.
  scenarios.orders = {
    executor: 'constant-vus',
    exec: 'orders',
    startTime: '4m30s',
    vus: 1,
    duration: '1m',
  };

  // Validacao do Rate Limiter.
  scenarios.rate_limit = {
    executor: 'shared-iterations',
    exec: 'rateLimit',
    startTime: '5m40s',
    vus: 1,
    iterations: 1,
    maxDuration: '10s',
  };

  Object.assign(thresholds, {
    'http_req_duration{scenario:events}': ['p(95)<10000'],
    'checks{scenario:events}': ['rate>0.99'],

    // Cenario orders: pagamento confirmado com HTTP 201.
    'http_req_duration{scenario:orders,type:valid}': ['p(95)<2000'],
    'checks{scenario:orders,type:valid}': ['rate>0.99'],

    'checks{scenario:rate_limit}': ['rate>0.99'],

    // Respostas 4xx esperadas nao sao falhas HTTP. O teste de
    // resiliencia tem limites proprios e nao entra nesta taxa.
    'http_req_failed{suite:part1}': ['rate<0.01'],
  });

  // Cenario de carga direta sobre o Order.
  if (ORDER_URL) {
    // Envia ate 20 compras por segundo durante 30 segundos.
    // Apenas pagamentos confirmados geram OrderCreated.
    scenarios.queue_burst = {
      executor: 'constant-arrival-rate',
      exec: 'queueBurst',
      startTime: '5m55s',
      rate: 20,
      timeUnit: '1s',
      duration: '30s',
      preAllocatedVUs: 20,
      maxVUs: 60,
    };

    thresholds['checks{scenario:queue_burst}'] = ['rate>0.95'];
  }

  for (const name of Object.keys(scenarios)) {
    scenarios[name].tags = { suite: 'part1' };
  }
}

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

// Cenario 1: consulta de eventos.
export function events() {
  if (Math.random() < ERROR_RATIO) {
    expectedError(
      'GET',
      `${BASE_URL}/events/${UNKNOWN_EVENT_ID}`,
      null,
      404,
      'unknown event is 404'
    );
  } else {
    const res = http.get(
      `${BASE_URL}/events`
    );

    check(res, {
      'status is 200': (r) => r.status === 200,
    });
  }

  sleep(0.1);
}

// Cenario 2: fluxo de compra com pagamento sincrono.
export function orders() {
  // 1) Criar compra valida.
  const order = {
    event_id: randomInt(1, 20),
    quantity: randomInt(1, 4),
    email: `user${__VU}_${__ITER}@ticketmei.pt`,
  };

  const res = http.post(
    `${BASE_URL}/orders`,
    JSON.stringify(order),
    {
      headers: HEADERS,
      tags: {
        type: 'valid',
      },
    }
  );

  // Pagamento aprovado devolve HTTP 201 e status CONFIRMED.
  check(
    res,
    {
      'status is 201': (r) =>
        r.status === 201,

      'order is CONFIRMED': (r) =>
        r.status === 201 &&
        r.json('status') === 'CONFIRMED',

      'has order_id': (r) =>
        r.status === 201 &&
        typeof r.json('order_id') === 'string',

      'echoes event_id and quantity': (r) =>
        r.status === 201 &&
        r.json('event_id') === order.event_id &&
        r.json('quantity') === order.quantity,
    },
    {
      type: 'valid',
    }
  );

  // 2) Consultar o estado da compra.
  // Apenas consultar quando a criacao foi confirmada.
  const orderId =
    res.status === 201
      ? res.json('order_id')
      : null;

  for (let i = 0; i < 15; i++) {
    sleep(1);
    lookups++;

    if (
      ERROR_EVERY &&
      lookups % ERROR_EVERY === 0
    ) {
      expectedError(
        'GET',
        `${BASE_URL}/orders/${UNKNOWN_ORDER_ID}`,
        null,
        404,
        'unknown order is 404'
      );
    } else if (orderId) {
      const lookup = http.get(
        `${BASE_URL}/orders/${orderId}`,
        {
          tags: {
            type: 'lookup',
          },
        }
      );

      check(
        lookup,
        {
          'order lookup is 200': (r) =>
            r.status === 200,

          'order remains CONFIRMED': (r) =>
            r.status === 200 &&
            r.json('status') === 'CONFIRMED',
        },
        {
          type: 'lookup',
        }
      );
    }
  }
}

// Cenario 3: verificar o Rate Limiter.
export function rateLimit() {
  const invalidOrder = JSON.stringify({
    event_id: 1,
    quantity: 0,
    email: 'rate-limit@ticketmei.pt',
  });

  const requests = Array.from(
    { length: 6 },
    () => [
      'POST',
      `${BASE_URL}/orders`,
      invalidOrder,
      {
        headers: HEADERS,
        tags: {
          type: 'rate_limit',
        },
        responseCallback: http.expectedStatuses(
          422,
          429
        ),
      },
    ]
  );

  const responses = http.batch(requests);

  check(responses, {
    'burst is rejected with 429': (results) =>
      results.some(
        (response) => response.status === 429
      ),

    'burst responses are 422 or 429': (results) =>
      results.every(
        (response) =>
          response.status === 422 ||
          response.status === 429
      ),
  });
}

// Cenario 4: carga sobre Order + Payment + RabbitMQ.
export function queueBurst() {
  // Uma fracao das compras excede o limite de bilhetes.
  if (Math.random() < ERROR_RATIO) {
    const tooMany = JSON.stringify({
      event_id: 1,
      quantity: 99,
      email: 'too-many@ticketmei.pt',
    });

    expectedError(
      'POST',
      `${ORDER_URL}/orders`,
      tooMany,
      422,
      'too many tickets is 422'
    );

    return;
  }

  // Criar uma compra valida.
  const order = {
    event_id: randomInt(1, 20),
    quantity: randomInt(1, 4),
    email: `queue${__VU}_${__ITER}@ticketmei.pt`,
  };

  const res = http.post(
    `${ORDER_URL}/orders`,
    JSON.stringify(order),
    {
      headers: HEADERS,
      tags: {
        type: 'queue',
      },
    }
  );

  // Apenas pagamento aprovado deve produzir HTTP 201.
  check(res, {
    'queue order confirmed (201)': (r) =>
      r.status === 201,

    'queue order is CONFIRMED': (r) =>
      r.status === 201 &&
      r.json('status') === 'CONFIRMED',
  });
}

// =====================================================================
// Parte II, Fase 1: circuit breaker entre Order e Payment
// =====================================================================
//
// Carga constante de RATE POST /orders por segundo, com degradacao do
// Payment a meio do teste durante 2 minutos e reposicao no fim:
//
//   baseline  -> Payment normal
//   degraded  -> FAULT_MODE=latency (10 s) ou FAULT_MODE=errors (80% HTTP 500)
//   recovery  -> Payment reposto, margem para HALF-OPEN -> CLOSED
//   recovered -> compras novamente confirmadas
//
// A carga vai direta ao Order: o rate limiter do API Gateway (limite por
// IP) rejeitaria quase toda a carga, que vem de um unico IP.

const NORMAL = { error_rate: 0, delay_seconds: 0 };
const FAULTS = {
  latency: { error_rate: 0, delay_seconds: 10 },
  errors: { error_rate: 0.8, delay_seconds: 0 },
};
const FAULT_MODE = __ENV.FAULT_MODE || 'latency';

if (RUN_RESILIENCE && !FAULTS[FAULT_MODE]) {
  throw new Error(`FAULT_MODE invalido: "${FAULT_MODE}" (usar latency ou errors)`);
}

const RATE = positiveInt('RATE', 50);
const BASELINE_S = positiveInt('BASELINE_SECONDS', 60);
const DEGRADED_S = positiveInt('DEGRADED_SECONDS', 120);
const RECOVERY_S = positiveInt('RECOVERY_SECONDS', 30);
const RECOVERED_S = positiveInt('RECOVERED_SECONDS', 60);
const TOTAL_S = BASELINE_S + DEGRADED_S + RECOVERY_S + RECOVERED_S;

// Com SUITE=all, o teste de resiliencia so comeca depois da Parte I.
const RESILIENCE_START_S = RUN_PART1 ? PART1_SECONDS : 0;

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

if (RUN_RESILIENCE) {
  scenarios.cb_orders = {
    executor: 'constant-arrival-rate',
    exec: 'createOrder',
    startTime: `${RESILIENCE_START_S}s`,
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
    startTime: `${RESILIENCE_START_S + BASELINE_S}s`,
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
}

export const options = {
  scenarios,
  thresholds,
};

function postOrder(tags) {
  return http.post(
    `${ORDER_URL}/orders`,
    JSON.stringify({
      event_id: randomInt(1, 20),
      quantity: randomInt(1, 4),
      email: `k6_${randomInt(1, 100000)}@ticketmei.pt`,
    }),
    // Os VUs podem ficar inativos durante a abertura do circuito. Evitar
    // reutilizar uma ligação expirada sem repetir uma compra de resultado incerto.
    { headers: { ...HEADERS, Connection: 'close' }, tags, timeout: '30s' }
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

export function setup() {
  log(`SUITE=${SUITE}`);

  if (!RUN_RESILIENCE) {
    return;
  }

  if (!configureFaults(NORMAL)) {
    exec.test.abort(`Nao foi possivel repor o Payment em ${PAYMENT_URL}`);
  }

  // Esperar que o circuito esteja CLOSED (ex.: depois de um ensaio anterior).
  for (let attempt = 0; attempt < 10; attempt++) {
    const response = postOrder({ type: 'preflight' });

    if (response.status === 201) {
      log(
        `Resiliencia: ${RATE} pedidos/s a partir de ${RESILIENCE_START_S} s, ` +
        `perfil "${FAULT_MODE}", ` +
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
  } else if (!response.status) {
    log(`Falha de transporte em POST /orders: phase=${phase} vu=${__VU} iter=${__ITER} code=${response.error_code} error=${response.error}`);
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
  if (RUN_RESILIENCE && !configureFaults(NORMAL)) {
    console.error('ATENCAO: repor manualmente o Payment (error_rate=0, delay_seconds=0)');
  }
}
