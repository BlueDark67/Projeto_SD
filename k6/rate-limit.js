import http from 'k6/http';
import { check } from 'k6';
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
