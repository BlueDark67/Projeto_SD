// Ponto de entrada das suites. Cada teste tambem pode correr isoladamente.
import * as eventsTest from './events.js';
import * as ordersTest from './orders.js';
import * as rateTest from './rate-limit.js';
import * as queueTest from './queue-burst.js';
import * as circuit from './circuit-breaker.js';
import * as saga from './saga.js';
import { log } from './common.js';
import { prepareLoad } from './stock.js';
import { Counter } from 'k6/metrics';

const SUITES = ['all', 'part1', 'resilience', 'saga'];
const SUITE = __ENV.SUITE || 'all';

if (!SUITES.includes(SUITE)) {
  throw new Error(`SUITE invalido: "${SUITE}" (usar ${SUITES.join(', ')})`);
}

const RUN_PART1 = SUITE === 'all' || SUITE === 'part1';
const RUN_RESILIENCE = SUITE === 'all' || SUITE === 'resilience';
const RUN_SAGA = SUITE === 'all' || SUITE === 'saga';
const verified = new Counter('saga_verified');

export const events = eventsTest.events;
export const orders = ordersTest.orders;
export const rateLimit = rateTest.rateLimit;
export const queueBurst = queueTest.queueBurst;
export const createOrder = circuit.createOrder;
export const degradePayment = circuit.degradePayment;
export const purchaseBurst = saga.purchaseBurst;

// Fim do ultimo cenario da Parte I (queue_burst: 5m55s + 30s),
// com margem para os pedidos em curso terminarem.
const PART1_SECONDS = 400;
export const options = { teardownTimeout: '30s', scenarios: {}, thresholds: {} };

function include(test, startTime) {
  for (const [name, scenario] of Object.entries(test.scenarios)) {
    options.scenarios[name] = startTime ? { ...scenario, startTime } : scenario;
  }
  Object.assign(options.thresholds, test.thresholds);
}

if (RUN_PART1) {
  include(eventsTest.options);
  include(ordersTest.options, '4m30s');
  include(rateTest.options, '5m40s');
  if (__ENV.ORDER_URL || RUN_RESILIENCE) include(queueTest.options, '5m55s');
}
if (RUN_RESILIENCE) include(circuit.circuitOptions(RUN_PART1 ? PART1_SECONDS : 0));
if (RUN_SAGA) include(saga.options);
if (SUITE === 'all') {
  // Only GET /events runs alongside the burst. Check the counters after
  // maxDuration + gracefulStop, before the first normal purchase at 270s.
  options.scenarios.verify_saga = {
    executor: 'shared-iterations', exec: 'verifySaga', vus: 1, iterations: 1,
    startTime: '215s', maxDuration: '30s',
  };
  options.thresholds.saga_verified = ['count==1'];
}

export function verifySaga(data) {
  // Keep the threshold active even if a verification throws before completion.
  verified.add(0);
  saga.teardown(data);
  verified.add(1);
}

export function setup() {
  log(`SUITE=${SUITE}`);
  if (RUN_RESILIENCE) circuit.setup();
  else if (RUN_PART1) prepareLoad();
  if (RUN_SAGA) return saga.setup();
}

export function teardown(data) {
  if (SUITE === 'saga') return saga.teardown(data);
  if (RUN_RESILIENCE) circuit.teardown();
}
