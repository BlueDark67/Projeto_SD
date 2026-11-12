import http from 'k6/http';
import { check, sleep } from 'k6';

const BASE_URL = __ENV.BASE_URL || 'http://api-gateway:8000';

export const options = {
  scenarios: {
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
  },
  thresholds: {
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
  },
};

const HEADERS = { 'Content-Type': 'application/json' };

function randomInt(min, max) {
  return Math.floor(Math.random() * (max - min + 1)) + min;
}

// Cenario 1: consulta de eventos
export function events() {
  const res = http.get(`${BASE_URL}/events`);
  check(res, {
    'status is 200': (r) => r.status === 200,
  });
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

  sleep(15);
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
