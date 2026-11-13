import http from 'k6/http';
import { check, sleep } from 'k6';

const BASE_URL = __ENV.BASE_URL || 'http://api-gateway:8000';
// Endereco direto do Order, usado apenas pelo cenario queue_burst.
// Sem ORDER_URL o cenario nao e executado.
const ORDER_URL = __ENV.ORDER_URL || '';
// Fracao de pedidos com erro propositado (4xx), para demonstrar o painel
// "Taxa de erros HTTP". ERROR_RATIO=0 desativa a injecao de erros.
const ERROR_RATIO =
  __ENV.ERROR_RATIO !== undefined ? Number(__ENV.ERROR_RATIO) : 0.05;
const UNKNOWN_EVENT_ID = 999999;
const UNKNOWN_ORDER_ID = '00000000-0000-0000-0000-000000000000';
// Cenario orders: 1 consulta com erro em cada ERROR_EVERY (20 com 0.05).
const ERROR_EVERY = ERROR_RATIO > 0 ? Math.round(1 / ERROR_RATIO) : 0;
let lookups = 0; // contador por VU (o cenario orders usa 1 VU)

const scenarios = {
    events: {
      executor: 'ramping-vus',
      exec: 'events',
      stages: [
        { duration: '2m', target: 50 },  // Ramp-up to 50 Virtual Users over 2 minutes
        { duration: '1m30s', target: 50 }, // Sustain 50 Virtual Users for 1m30s
        { duration: '30s', target: 0 },  // Scale down
      ],
    },
    // Duracao total do teste: cerca de 5m45s (limite de 7 minutos para a demonstracao).
    orders: {
      executor: 'constant-vus',
      exec: 'orders',
      startTime: '4m30s', // 4m do cenario events + 30s de gracefulRampDown
      vus: 1,
      duration: '1m', // 4 compras (0 s, 15 s, 30 s, 45 s), abaixo do limite de 5 por janela
    },
    rate_limit: {
      executor: 'shared-iterations',
      exec: 'rateLimit',
      startTime: '5m40s', // depois de a janela de 60 s aberta pela 1.a compra (4m30s) expirar
      vus: 1,
      iterations: 1,
      maxDuration: '10s',
    },
};

const thresholds = {
    // Cenario events
    'http_req_duration{scenario:events}': ['p(95)<10000'], // 95% dos pedidos abaixo de 10 s
    'checks{scenario:events}': ['rate>0.99'],

    // Cenario orders: compras validas com 202 Accepted e rapidas
    'http_req_duration{scenario:orders,type:valid}': ['p(95)<2000'], // 95% das compras abaixo de 2 s
    'checks{scenario:orders,type:valid}': ['rate>0.99'],
    // O burst ultrapassa o limite de cinco pedidos por janela de 60 segundos
    'checks{scenario:rate_limit}': ['rate>0.99'],

    // 422 e 429 esperados nao contam como pedidos HTTP falhados.
    http_req_failed: ['rate<0.01'],
};

if (ORDER_URL) {
  // Cenario 4: rajada de compras enviada diretamente ao Order (sem passar pelo
  // Gateway e pelo rate limiter). Produz ~20 mensagens/s, acima da capacidade
  // do Notification (~10/s, 100 ms por mensagem), para encher a fila
  // order_created e demonstrar o painel "Mensagens na fila order_created".
  scenarios.queue_burst = {
    executor: 'constant-arrival-rate',
    exec: 'queueBurst',
    startTime: '5m55s', // depois do cenario rate_limit
    rate: 20,
    timeUnit: '1s',
    duration: '30s',
    preAllocatedVUs: 20,
    maxVUs: 60,
  };
  thresholds['checks{scenario:queue_burst}'] = ['rate>0.95'];
}

export const options = { scenarios, thresholds };

const HEADERS = { 'Content-Type': 'application/json' };

function randomInt(min, max) {
  return Math.floor(Math.random() * (max - min + 1)) + min;
}

// Pedido com erro propositado: o status esperado nao conta como falha HTTP.
function expectedError(method, url, body, status, checkName) {
  const res = http.request(method, url, body, {
    headers: HEADERS,
    tags: { type: 'error' },
    responseCallback: http.expectedStatuses(status),
  });
  check(res, { [checkName]: (r) => r.status === status }, { type: 'error' });
}

// Cenario 1: consulta de eventos
// Com ERROR_RATIO, uma fracao dos pedidos pede um evento inexistente:
// 404 no Catalog e no Gateway.
export function events() {
  if (Math.random() < ERROR_RATIO) {
    expectedError('GET', `${BASE_URL}/events/${UNKNOWN_EVENT_ID}`, null, 404,
      'unknown event is 404');
  } else {
    const res = http.get(`${BASE_URL}/events`);
    check(res, {
      'status is 200': (r) => r.status === 200,
    });
  }
  sleep(0.1);
}

// Cenario 2: fluxo de compra
export function orders() {
  // 1) Compra valida
  const order = {
    event_id: randomInt(1, 20),
    quantity: randomInt(1, 4),
    email: `user${__VU}_${__ITER}@ticketmei.pt`,
  };

  const res = http.post(`${BASE_URL}/orders`, JSON.stringify(order), {
    headers: HEADERS,
    tags: { type: 'valid' },
  });

  check(
    res,
    {
      'status is 202': (r) => r.status === 202,
      'order is PENDING': (r) => r.json('status') === 'PENDING',
      'has order_id': (r) => typeof r.json('order_id') === 'string',
      'echoes event_id and quantity': (r) =>
        r.json('event_id') === order.event_id &&
        r.json('quantity') === order.quantity,
    },
    { type: 'valid' },
  );

  // 2) O cliente consulta o estado da compra uma vez por segundo durante 15 s.
  // GET /orders/{id} nao passa pelo rate limiter, por isso nao afeta as compras.
  // Com ERROR_RATIO, 1 em cada 1/ERROR_RATIO consultas (1 em 20 com 0.05) pede
  // uma compra inexistente: 404 no Order e no Gateway. Em 4 iteracoes sao
  // 4 compras + 60 consultas, das quais 3 com erro (~5% dos pedidos ao Order).
  // E deterministico porque a amostra e pequena demais para usar Math.random().
  const orderId = res.status === 202 ? res.json('order_id') : null;

  for (let i = 0; i < 15; i++) {
    sleep(1);
    lookups++;

    if (ERROR_EVERY && lookups % ERROR_EVERY === 0) {
      expectedError('GET', `${BASE_URL}/orders/${UNKNOWN_ORDER_ID}`, null, 404,
        'unknown order is 404');
    } else if (orderId) {
      const lookup = http.get(`${BASE_URL}/orders/${orderId}`, {
        tags: { type: 'lookup' },
      });
      check(lookup, { 'order lookup is 200': (r) => r.status === 200 },
        { type: 'lookup' });
    }
  }
}

// Cenario 3: confirma que um burst acima do limite recebe HTTP 429.
export function rateLimit() {
  const invalidOrder = JSON.stringify({
    event_id: 1,
    quantity: 0,
    email: 'rate-limit@ticketmei.pt',
  });
  const requests = Array.from({ length: 6 }, () => [
    'POST',
    `${BASE_URL}/orders`,
    invalidOrder,
    {
      headers: HEADERS,
      tags: { type: 'rate_limit' },
      responseCallback: http.expectedStatuses(422, 429),
    },
  ]);
  const responses = http.batch(requests);

  check(responses, {
    'burst is rejected with 429': (results) =>
      results.some((response) => response.status === 429),
    'burst responses are 422 or 429': (results) =>
      results.every((response) => response.status === 422 || response.status === 429),
  });
}

// Cenario 4: cada compra publica uma mensagem OrderCreated na fila.
// Com ERROR_RATIO, uma fracao das compras excede o limite de bilhetes: 422 no Order.
export function queueBurst() {
  if (Math.random() < ERROR_RATIO) {
    const tooMany = JSON.stringify({
      event_id: 1,
      quantity: 99,
      email: 'too-many@ticketmei.pt',
    });
    expectedError('POST', `${ORDER_URL}/orders`, tooMany, 422,
      'too many tickets is 422');
    return;
  }

  const order = {
    event_id: randomInt(1, 20),
    quantity: randomInt(1, 4),
    email: `queue${__VU}_${__ITER}@ticketmei.pt`,
  };

  const res = http.post(`${ORDER_URL}/orders`, JSON.stringify(order), {
    headers: HEADERS,
    tags: { type: 'queue' },
  });

  check(res, {
    'queue order accepted (202)': (r) => r.status === 202,
  });
}
