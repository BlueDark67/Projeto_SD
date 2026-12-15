import http from 'k6/http';
import { check, sleep } from 'k6';
import { BASE_URL, ERROR_RATIO, expectedError, part1Options } from './common.js';

const UNKNOWN_EVENT_ID = 999999;

export const options = part1Options('events', {
  executor: 'ramping-vus',
  exec: 'events',
  stages: [
    { duration: '2m', target: 50 },
    { duration: '1m30s', target: 50 },
    { duration: '30s', target: 0 },
  ],
}, {
  'http_req_duration{scenario:events}': ['p(95)<10000'],
  'checks{scenario:events}': ['rate>0.99'],
});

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
