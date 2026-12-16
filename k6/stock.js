import http from 'k6/http';
import { HEADERS, randomInt, readJson } from './common.js';

const local = __ENV.LOCAL_TEST_EVENTS === 'true';
const catalog = __ENV.CATALOG_URL || 'http://catalog:8001';
const inventory = __ENV.INVENTORY_URL || 'http://inventory:8005';

export function loadEventId() {
  return local ? randomInt(101, 120) : randomInt(1, 20);
}

function testEvents() {
  const response = http.get(`${catalog}/events`);
  const events = readJson(response);
  if (response.status !== 200 || !Array.isArray(events)) {
    throw new Error('Catalog indisponivel');
  }
  return events;
}

// Seed only missing rows. Never replenish tickets already sold.
function available(event) {
  let response = http.get(`${inventory}/inventory/${event.id}`, {
    responseCallback: http.expectedStatuses(200, 404),
  });
  if (response.status === 404 && readJson(response).detail?.code === 'EVENT_NOT_FOUND') {
    response = http.post(`${inventory}/inventory/stock`,
      JSON.stringify({ event_id: event.id, total_tickets: event.total_tickets }),
      { headers: HEADERS });
  }
  const stock = readJson(response);
  if (response.status !== 200 || stock.event_id !== event.id ||
      stock.total_tickets !== event.total_tickets || !Number.isInteger(stock.available_tickets)) {
    throw new Error(`Stock invalido para o evento k6 ${event.id}`);
  }
  return stock.available_tickets;
}

export function prepareLoad() {
  if (!local) return;
  const events = testEvents();
  for (let id = 101; id <= 120; id++) {
    const event = events.find(e => e.id === id && e.name === `k6 Carga ${id}`);
    if (!event) throw new Error(`Atualize o Catalog local. Falta o evento k6 ${id}`);
    if (available(event) < 20000) throw new Error(`Stock insuficiente no evento k6 ${id}`);
  }
}

export function sagaEventId(tickets) {
  if (!local) return 100;
  const event = testEvents().find(e => e.name === `k6 Saga ${e.id}` &&
    e.total_tickets === tickets && available(e) === tickets);
  if (!event) throw new Error('Sem eventos k6 Saga livres. Adicione eventos ao Catalog local.');
  return event.id;
}
