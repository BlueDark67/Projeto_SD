import http from 'k6/http';
import { check, sleep } from 'k6';
import exec from 'k6/execution';
import { Counter, Trend } from 'k6/metrics';

const ORDER = __ENV.ORDER_URL || 'http://order:8002';
const CATALOG = __ENV.CATALOG_URL || 'http://catalog:8001';
const INVENTORY = __ENV.INVENTORY_URL || 'http://inventory:8005';
const PAYMENT = __ENV.PAYMENT_URL || 'http://payment:8004';
const VUS = 1000;
const TICKETS = 20;
const COMPENSATION_SAMPLES = VUS - TICKETS;
const JSON_HEADERS = { 'Content-Type': 'application/json' };
const EXPECTED_CHECKOUT = http.expectedStatuses(201, 502);

const confirmed = new Counter('saga_burst_confirmed');
const rejected = new Counter('saga_burst_rejected');
const compensated = new Counter('saga_verified_compensations');
const checkoutLatency = new Trend('saga_checkout_http_duration', true);

export const options = {
  scenarios: {
    purchase_burst: {
      executor: 'per-vu-iterations',
      vus: VUS,
      iterations: 1,
      maxDuration: '3m',
    },
  },
  teardownTimeout: '30s',
  thresholds: {
    'checks{stage:burst_dispatch}': ['rate==1'],
    'checks{stage:persisted_state}': ['rate==1'],
    dropped_iterations: ['count==0'],
    saga_burst_confirmed: [`count==${TICKETS}`],
    saga_verified_compensations: [`count==${COMPENSATION_SAMPLES}`],
    saga_burst_rejected: ['count==0'],
    'saga_checkout_http_duration{outcome:success}': ['p(95)>=0'],
    'saga_checkout_http_duration{outcome:compensated}': ['p(95)>=0'],
  },
};

function requireCondition(condition, message) {
  if (!condition) throw new Error(message);
}

function json(response) {
  try {
    return response.json() || {};
  } catch {
    return {};
  }
}

function setFaultRate(errorRate) {
  const response = http.post(
    `${PAYMENT}/payments/configure-faults`,
    JSON.stringify({ error_rate: errorRate, delay_seconds: 0 }),
    { headers: JSON_HEADERS, timeout: '10s' }
  );
  const state = json(response);
  requireCondition(
    response.status === 200 && state.error_rate === errorRate && state.delay_seconds === 0,
    `Failed to configure Payment (error_rate=${errorRate}): HTTP ${response.status}`
  );
}

function stockMatches(response, eventId, total, available) {
  const stock = json(response);
  return response.status === 200 && stock.event_id === eventId &&
    stock.total_tickets === total && stock.available_tickets === available;
}

function createStock(eventId, tickets) {
  const existing = http.get(`${INVENTORY}/inventory/${eventId}`, {
    responseCallback: http.expectedStatuses(404), timeout: '10s',
  });
  requireCondition(
    existing.status === 404 && json(existing).detail?.code === 'EVENT_NOT_FOUND',
    `Inventory event ${eventId} must be unused (HTTP ${existing.status})`
  );
  const response = http.post(
    `${INVENTORY}/inventory/stock`,
    JSON.stringify({ event_id: eventId, total_tickets: tickets }),
    { headers: JSON_HEADERS, timeout: '10s' }
  );
  requireCondition(stockMatches(response, eventId, tickets, tickets),
    `Failed to seed event ${eventId}: HTTP ${response.status}`);
}

function checkout(eventId, email) {
  return http.post(
    `${ORDER}/orders`,
    JSON.stringify({ event_id: eventId, quantity: 1, email }),
    { headers: JSON_HEADERS, responseCallback: EXPECTED_CHECKOUT, timeout: '120s' }
  );
}

function checkoutOutcome(response, body) {
  if (!body.order_id) return 'unexpected';
  if (response.status === 201 && body.status === 'CONFIRMED') return 'success';
  if (body.status !== 'FAILED') return 'unexpected';
  if (response.status === 409 && body.error === 'Insufficient stock') return 'rejected';
  if (response.status === 502 && body.error === 'Payment rejected') return 'compensated';
  return 'unexpected';
}

function persistedStateMatches(orderId, eventId, email, outcome, price) {
  if (outcome !== 'success' && outcome !== 'compensated') return false;
  const [orderResponse, paymentResponse] = http.batch([
    ['GET', `${ORDER}/orders/${orderId}`, null, { timeout: '15s' }],
    ['GET', `${PAYMENT}/payments/orders/${orderId}`, null, { timeout: '15s' }],
  ]);
  const order = json(orderResponse);
  const payment = json(paymentResponse);
  const orderStatus = outcome === 'success' ? 'CONFIRMED' : 'FAILED';
  const paymentStatus = { success: 'SUCCESS', compensated: 'FAILED' };
  return orderResponse.status === 200 && order.order_id === orderId &&
    order.event_id === eventId && order.quantity === 1 && order.email === email &&
    order.status === orderStatus && paymentResponse.status === 200 &&
    payment.order_id === orderId && payment.status === paymentStatus[outcome] &&
    payment.payment?.order_id === orderId && payment.payment.status === payment.status &&
    Number(payment.payment.amount) === price && Number(order.total_amount) === price;
}

function sagaDurations() {
  const response = http.get(`${ORDER}/metrics`, { timeout: '10s' });
  requireCondition(response.status === 200 &&
    response.body.includes('# TYPE saga_duration_seconds histogram'),
    'Order must expose the saga_duration_seconds histogram');
  const histograms = { success: { sum: 0, count: 0 }, compensated: { sum: 0, count: 0 } };
  for (const match of response.body.matchAll(
    /^saga_duration_seconds_(sum|count)\{outcome="(success|compensated)"\}\s+(\S+)/gm
  )) {
    histograms[match[2]][match[1]] = Number(match[3]);
  }
  for (const outcome of ['success', 'failed']) {
    const prefix = `saga_compensations_executed_total{outcome="${outcome}"} `;
    const line = response.body.split('\n').find((entry) => entry.startsWith(prefix));
    requireCondition(line, `Missing compensation counter for ${outcome}`);
    histograms[outcome + 'Releases'] = Number(line.slice(prefix.length));
  }
  return histograms;
}

function meanMilliseconds(before, after, expectedCount) {
  const count = after.count - before.count;
  const elapsed = after.sum - before.sum;
  requireCondition(count === expectedCount && Number.isFinite(elapsed) && elapsed >= 0,
    `Expected ${expectedCount} Saga duration samples, observed ${count}`);
  return 1000 * elapsed / count;
}

export function setup() {
  const before = sagaDurations();
  const eventId = 1;
  const event = http.get(`${CATALOG}/events/${eventId}`);
  const price = Number(json(event).base_price);
  requireCondition(event.status === 200 && price > 0, 'Missing Catalog price');
  createStock(eventId, TICKETS);
  const ready = http.post(
    `${ORDER}/test/burst?tickets=${TICKETS}&failures=${COMPENSATION_SAMPLES}`
  );
  requireCondition(ready.status === 200 && json(ready).ready,
    'Start Order with k6/saga-compose.yml before running the burst');
  // Align all VUs to an absolute second after their initialization.
  const startAt = Math.ceil((Date.now() + 15000) / 1000) * 1000;
  console.log(`Starting ${VUS} purchases for event ${eventId} at ${new Date(startAt).toISOString()}`);
  return { eventId, price, startAt, before };
}

export default function ({ eventId, price, startAt }) {
  const email = `saga-${eventId}-${exec.vu.idInTest}@ticketmei.pt`;
  while (Date.now() < startAt) {
    sleep(Math.max(0, startAt - Date.now()) / 1000);
  }
  const startedAt = Date.now();
  const response = checkout(eventId, email);
  check(startedAt, { 'purchase launched in the shared second': (time) => time - startAt < 1000 },
    { stage: 'burst_dispatch' });

  const body = json(response);
  const outcome = checkoutOutcome(response, body);
  confirmed.add(Number(outcome === 'success'));
  rejected.add(Number(outcome === 'rejected'));
  if (outcome === 'success' || outcome === 'compensated') {
    checkoutLatency.add(response.timings.duration, { outcome });
  }

  // Give the burst time to drain before issuing the read-back traffic.
  const readAt = startAt + 30000 + (exec.vu.idInTest % 100) * 50;
  if (Date.now() < readAt) sleep(Math.max(0, readAt - Date.now()) / 1000);
  const consistent = persistedStateMatches(body.order_id, eventId, email, outcome, price);
  compensated.add(Number(consistent && outcome === 'compensated'));
  if (!check(consistent, { 'persisted Order and Payment match checkout': (ok) => ok },
    { stage: 'persisted_state' }) && exec.vu.idInTest <= 10) {
    console.error(`Inconsistent checkout: HTTP ${response.status}, outcome=${outcome}, order=${body.order_id}`);
  }
}

export function teardown({ eventId, before }) {
  setFaultRate(0);
  const remaining = http.get(`${INVENTORY}/inventory/${eventId}`, { timeout: '10s' });
  requireCondition(stockMatches(remaining, eventId, TICKETS, 0),
    `Event ${eventId} must have zero available tickets after the burst`);
  const afterBurst = sagaDurations();
  requireCondition(afterBurst.successReleases - before.successReleases === COMPENSATION_SAMPLES &&
    afterBurst.failedReleases === before.failedReleases,
    'Expected 980 successful releases and no failed releases during the burst');
  const successMean = meanMilliseconds(before.success, afterBurst.success, TICKETS);

  const compensationMean = meanMilliseconds(
    before.compensated, afterBurst.compensated, COMPENSATION_SAMPLES);
  console.log(`Mean persisted Saga duration: success=${successMean.toFixed(2)} ms (n=${TICKETS}), ` +
    `compensated=${compensationMean.toFixed(2)} ms (n=${COMPENSATION_SAMPLES})`);
}
