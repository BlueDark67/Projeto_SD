import http from 'k6/http';
import { check, sleep } from 'k6';
import { BASE_URL, HEADERS, part1Options } from './common.js';

export const options = part1Options('rate_limit', {
  executor: 'shared-iterations',
  exec: 'rateLimit',
  vus: 1,
  iterations: 1,
  maxDuration: '10s',
}, {
  'checks{scenario:rate_limit}': ['rate>0.99'],
});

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

  const limited = check(responses, {
    'five requests reach Order': (results) =>
      results.filter((r) => r.status === 422).length === 5,
    'one request is rate limited': (results) =>
      results.filter((r) => r.status === 429).length === 1,
  });
  if (!limited) {
    console.error(`Limite por IP, esperados cinco 422 e um 429, recebidos [${responses.map(r => r.status).join(', ')}]`);
  }

  // A margem de 100 ms permite que a janela de um segundo expire no Redis.
  sleep(1.1);
  const retry = http.post(`${BASE_URL}/orders`, invalidOrder, {
    headers: HEADERS,
    tags: { type: 'rate_limit' },
    responseCallback: http.expectedStatuses(422),
  });
  check(retry, {
    'Order receives requests again after one second': (r) => r.status === 422,
  });
}
