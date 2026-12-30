import http from 'k6/http';
import { check, sleep } from 'k6';
import exec from 'k6/execution';
import { sagaEventId } from './stock.js';
import { Counter, Trend } from 'k6/metrics';
import { ORDER_URL, PAYMENT_URL, HEADERS, NORMAL, readJson, configureFaults } from './common.js';

// Parte II, Fase 2: Saga com 1000 compras e 20 bilhetes.
const CATALOG_URL = __ENV.CATALOG_URL || 'http://catalog:8001';
const INVENTORY_URL = __ENV.INVENTORY_URL || 'http://inventory:8005';
const VUS = 1000;
const TICKETS = 20;
const COMPENSATION_SAMPLES = VUS - TICKETS;
const CHECKOUT_TIMEOUT_S = 120;
const READ_SPACING_MS = 30;
const EXPECTED_CHECKOUT = http.expectedStatuses(201, 502);

const confirmed = new Counter('saga_burst_confirmed');
const rejected = new Counter('saga_burst_rejected');
const compensated = new Counter('saga_verified_compensations');
const checkoutLatency = new Trend('saga_checkout_http_duration', true);

export const options = {
  teardownTimeout: '30s',
  scenarios: {
    purchase_burst: {
      exec: 'purchaseBurst',
      executor: 'per-vu-iterations',
      vus: VUS,
      iterations: 1,
      maxDuration: '3m20s',
      gracefulStop: '10s',
    },
  },
  thresholds: {
    'checks{stage:burst_dispatch}': ['rate==1'],
    'checks{stage:persisted_state}': ['rate==1'],
    'iterations{scenario:purchase_burst}': [`count==${VUS}`],
    dropped_iterations: ['count==0'],
    saga_burst_confirmed: [`count==${TICKETS}`],
    saga_verified_compensations: [`count==${COMPENSATION_SAMPLES}`],
    saga_burst_rejected: ['count==0'],
    'saga_checkout_http_duration{outcome:success}': ['p(95)>=0'],
    'saga_checkout_http_duration{outcome:compensated}': ['p(95)>=0'],
  },
};

// Parte II, Fase 2: preparacao, compras e verificacao da Saga.
function requireCondition(condition, message) {
  if (!condition) throw new Error(message);
}

function stockMatches(response, eventId, total, available) {
  const stock = readJson(response);
  return response.status === 200 && stock.event_id === eventId &&
    stock.total_tickets === total && stock.available_tickets === available;
}

function createStock(eventId, tickets) {
  const existing = http.get(`${INVENTORY_URL}/inventory/${eventId}`, {
    responseCallback: http.expectedStatuses(200, 404), timeout: '10s',
  });
  requireCondition(
    (existing.status === 404 && readJson(existing).detail?.code === 'EVENT_NOT_FOUND') ||
      stockMatches(existing, eventId, readJson(existing).total_tickets, readJson(existing).total_tickets),
    `Inventory event ${eventId} must be unused (HTTP ${existing.status})`
  );
  const response = http.post(
    `${INVENTORY_URL}/inventory/stock`,
    JSON.stringify({ event_id: eventId, total_tickets: tickets }),
    { headers: HEADERS, timeout: '10s' }
  );
  requireCondition(stockMatches(response, eventId, tickets, tickets),
    `Failed to seed event ${eventId}: HTTP ${response.status}`);
}

function checkout(eventId, email) {
  return http.post(
    `${ORDER_URL}/orders`,
    JSON.stringify({ event_id: eventId, quantity: 1, email }),
    { headers: HEADERS, responseCallback: EXPECTED_CHECKOUT, timeout: `${CHECKOUT_TIMEOUT_S}s` }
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
    ['GET', `${ORDER_URL}/orders/${orderId}`, null, { timeout: '15s' }],
    ['GET', `${PAYMENT_URL}/payments/orders/${orderId}`, null, { timeout: '15s' }],
  ]);
  const order = readJson(orderResponse);
  const payment = readJson(paymentResponse);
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
  const response = http.get(`${ORDER_URL}/metrics`, { timeout: '10s' });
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
  const eventId = sagaEventId(TICKETS);
  const event = http.get(`${CATALOG_URL}/events/${eventId}`);
  const price = Number(readJson(event).base_price);
  requireCondition(event.status === 200 && price > 0, 'Missing Catalog price');
  if (__ENV.LOCAL_TEST_EVENTS !== 'true') createStock(eventId, TICKETS);
  requireCondition(configureFaults(NORMAL, COMPENSATION_SAMPLES), 'Failed to configure declines');
  // Align all VUs to an absolute second after their initialization.
  const startAt = Math.ceil((Date.now() + 15000) / 1000) * 1000;
  console.log(`Starting ${VUS} purchases for event ${eventId} at ${new Date(startAt).toISOString()}`);
  return { eventId, price, startAt, before };
}

export function purchaseBurst({ eventId, price, startAt }) {
  const email = `saga-${eventId}-${exec.vu.idInTest}@ticketmei.pt`;
  while (Date.now() < startAt) {
    sleep(Math.max(0, startAt - Date.now()) / 1000);
  }
  const startedAt = Date.now();
  const response = checkout(eventId, email);
  check(startedAt, { 'purchase launched in the shared second': (time) => time - startAt < 1000 },
    { stage: 'burst_dispatch' });

  const body = readJson(response);
  const outcome = checkoutOutcome(response, body);
  confirmed.add(Number(outcome === 'success'));
  rejected.add(Number(outcome === 'rejected'));
  if (outcome === 'success' || outcome === 'compensated') {
    checkoutLatency.add(response.timings.duration, { outcome });
  }

  // Esperar pelo segundo de arranque e pelo timeout dos checkouts. Cada compra
  // tem uma posição única, mesmo com outros cenários a usar VUs na mesma suite.
  const readAt = startAt + (1 + CHECKOUT_TIMEOUT_S) * 1000
    + exec.scenario.iterationInTest * READ_SPACING_MS;
  if (Date.now() < readAt) sleep(Math.max(0, readAt - Date.now()) / 1000);
  const consistent = persistedStateMatches(body.order_id, eventId, email, outcome, price);
  compensated.add(Number(consistent && outcome === 'compensated'));
  if (!check(consistent, { 'persisted Order and Payment match checkout': (ok) => ok },
    { stage: 'persisted_state' }) && exec.vu.idInTest <= 10) {
    console.error(`Inconsistent checkout: HTTP ${response.status}, outcome=${outcome}, order=${body.order_id}`);
  }
}

export function teardown({ eventId, before }) {
  requireCondition(configureFaults(NORMAL), 'Failed to restore Payment');
  const remaining = http.get(`${INVENTORY_URL}/inventory/${eventId}`, { timeout: '10s' });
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
