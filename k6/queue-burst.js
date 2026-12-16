import http from 'k6/http';
import { loadEventId, prepareLoad } from './stock.js';
import { check } from 'k6';
import { ORDER_URL, HEADERS, ERROR_RATIO, expectedError, randomInt, part1Options } from './common.js';

export const setup = prepareLoad;

export const options = part1Options('queue_burst', {
  executor: 'constant-arrival-rate',
  exec: 'queueBurst',
  rate: 20,
  timeUnit: '1s',
  duration: '30s',
  preAllocatedVUs: 20,
  maxVUs: 60,
}, {
  'checks{scenario:queue_burst}': ['rate>0.95'],
});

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
    event_id: loadEventId(),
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
