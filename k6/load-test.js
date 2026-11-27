
import http from 'k6/http';
import { check, sleep } from 'k6';

const BASE_URL = __ENV.BASE_URL || 'http://api-gateway:8000';

// Endereco direto do Order, usado apenas pelo cenario queue_burst.
// Sem ORDER_URL o cenario nao e executado.
const ORDER_URL = __ENV.ORDER_URL || '';

// Fracao de pedidos com erro propositado (4xx), para demonstrar
// o painel "Taxa de erros HTTP".
const ERROR_RATIO =
  __ENV.ERROR_RATIO !== undefined
    ? Number(__ENV.ERROR_RATIO)
    : 0.05;

const UNKNOWN_EVENT_ID = 999999;
const UNKNOWN_ORDER_ID = '00000000-0000-0000-0000-000000000000';

// Cenario orders: 1 consulta com erro em cada ERROR_EVERY.
const ERROR_EVERY =
  ERROR_RATIO > 0
    ? Math.round(1 / ERROR_RATIO)
    : 0;

let lookups = 0;

// Configuracao dos cenarios
const scenarios = {
  events: {
    executor: 'ramping-vus',
    exec: 'events',
    stages: [
      { duration: '2m', target: 50 },
      { duration: '1m30s', target: 50 },
      { duration: '30s', target: 0 },
    ],
  },

  // Compras validas atraves do API Gateway.
  orders: {
    executor: 'constant-vus',
    exec: 'orders',
    startTime: '4m30s',
    vus: 1,
    duration: '1m',
  },

  // Validacao do Rate Limiter.
  rate_limit: {
    executor: 'shared-iterations',
    exec: 'rateLimit',
    startTime: '5m40s',
    vus: 1,
    iterations: 1,
    maxDuration: '10s',
  },
};

// Limites de desempenho
const thresholds = {
  // Cenario events
  'http_req_duration{scenario:events}': [
    'p(95)<10000',
  ],

  'checks{scenario:events}': [
    'rate>0.99',
  ],

  // Cenario orders: pagamento confirmado com HTTP 201.
  'http_req_duration{scenario:orders,type:valid}': [
    'p(95)<2000',
  ],

  'checks{scenario:orders,type:valid}': [
    'rate>0.99',
  ],

  // Validacao do Rate Limiter.
  'checks{scenario:rate_limit}': [
    'rate>0.99',
  ],

  // Respostas 4xx esperadas nao sao falhas HTTP.
  http_req_failed: [
    'rate<0.01',
  ],
};

// Cenario de carga direta sobre o Order.
if (ORDER_URL) {
  // Envia ate 20 compras por segundo durante 30 segundos.
  // Na Parte II, cada compra inclui pagamento sincrono.
  // Apenas pagamentos confirmados geram OrderCreated.
  scenarios.queue_burst = {
    executor: 'constant-arrival-rate',
    exec: 'queueBurst',
    startTime: '5m55s',
    rate: 20,
    timeUnit: '1s',
    duration: '30s',
    preAllocatedVUs: 20,
    maxVUs: 60,
  };

  thresholds['checks{scenario:queue_burst}'] = [
    'rate>0.95',
  ];
}

export const options = {
  scenarios,
  thresholds,
};

const HEADERS = {
  'Content-Type': 'application/json',
};

function randomInt(min, max) {
  return Math.floor(
    Math.random() * (max - min + 1)
  ) + min;
}

// Pedido com erro esperado.
function expectedError(method, url, body, status, checkName) {
  const res = http.request(method, url, body, {
    headers: HEADERS,
    tags: {
      type: 'error',
    },
    responseCallback: http.expectedStatuses(status),
  });

  check(
    res,
    {
      [checkName]: (r) => r.status === status,
    },
    {
      type: 'error',
    }
  );
}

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

// Cenario 2: fluxo de compra com pagamento sincrono.
export function orders() {
  // 1) Criar compra valida.
  const order = {
    event_id: randomInt(1, 20),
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

  // Na Parte II, pagamento aprovado devolve:
  // HTTP 201 e status CONFIRMED.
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
    event_id: randomInt(1, 20),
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
