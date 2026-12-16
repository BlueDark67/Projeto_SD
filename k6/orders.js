import http from 'k6/http';
import { loadEventId, prepareLoad } from './stock.js';
import { check, sleep } from 'k6';
import { BASE_URL, HEADERS, ERROR_RATIO, expectedError, randomInt, part1Options } from './common.js';

const UNKNOWN_ORDER_ID = '00000000-0000-0000-0000-000000000000';

// Cenario orders: 1 consulta com erro em cada ERROR_EVERY.
const ERROR_EVERY =
  ERROR_RATIO > 0
    ? Math.round(1 / ERROR_RATIO)
    : 0;
let lookups = 0;

export const setup = prepareLoad;

export const options = part1Options('orders', {
  executor: 'constant-vus',
  exec: 'orders',
  vus: 1,
  duration: '1m',
}, {
  'http_req_duration{scenario:orders,type:valid}': ['p(95)<2000'],
  'checks{scenario:orders,type:valid}': ['rate>0.99'],
});

// Cenario 2: fluxo de compra com pagamento sincrono.
export function orders() {
  // 1) Criar compra valida.
  const order = {
    event_id: loadEventId(),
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
