import http from 'k6/http';
import { check, sleep } from 'k6';

const BASE_URL = __ENV.BASE_URL || 'http://api-gateway:8000';

export const options = {
  scenarios: {
    events: {
      executor: 'ramping-vus',
      exec: 'events',
      stages: [
        { duration: '3m', target: 500 }, // Ramp-up to 500 Virtual Users over 3 minutes
        { duration: '2m', target: 500 }, // Sustain 500 Virtual Users for 2 minutes
        { duration: '30s', target: 0 },  // Scale down
      ],
    },
    orders: {
      executor: 'ramping-vus',
      exec: 'orders',
      startTime: '6m', // 5m30s do cenario events + 30s de gracefulRampDown
      stages: [
        { duration: '30s', target: 50 }, // Ramp-up ate 50 VUs
        { duration: '1m', target: 50 },  // Manter 50 VUs
        { duration: '15s', target: 0 },  // Scale down
      ],
    },
  },
  thresholds: {
    // Cenario events
    'http_req_duration{scenario:events}': ['p(95)<10000'], // 95% dos pedidos abaixo de 10 s
    'checks{scenario:events}': ['rate>0.99'],

    // Cenario orders: compras validas com 202 Accepted e rapidas
    'http_req_duration{scenario:orders,type:valid}': ['p(95)<2000'], // 95% das compras abaixo de 2 s
    'checks{scenario:orders,type:valid}': ['rate>0.99'],
    // Pedidos invalidos tem de ser rejeitados (422)
    'checks{scenario:orders,type:invalid}': ['rate>0.99'],

    // Global: menos de 1% de pedidos falhados
    // (os 422 esperados nao contam como falha, ver responseCallback)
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

  // 2) De vez em quando, um pedido invalido (quantidade 0) deve dar 422
  if (__ITER % 10 === 0) {
    const bad = http.post(
      `${BASE_URL}/orders`,
      JSON.stringify({ event_id: 1, quantity: 0, email: 'bad@ticketmei.pt' }),
      {
        headers: HEADERS,
        tags: { type: 'invalid' },
        responseCallback: http.expectedStatuses(422),
      },
    );

    check(
      bad,
      { 'invalid order rejected with 422': (r) => r.status === 422 },
      { type: 'invalid' },
    );
  }

  sleep(0.5);
}
