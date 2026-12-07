# Contrato HTTP — Order → Inventory

Estado: **proposta para alinhar com a Pessoa 1**, preparada em 07/12/2026 para a Parte II, Fase 2. `stock`, consulta, `reserve`, `release` e métricas estão implementados em `inventory/`. Falta a aprovação do grupo.

Os endpoints e os campos `event_id`, `total_tickets` e `available_tickets` são os do enunciado. Os códigos HTTP, as regras de repetição e os nomes das métricas são decisões do projeto.

## Geral

- Porta 8005. Serviço interno, não exposto fora do cluster. Base de dados própria (`INVENTORY_DATABASE_PATH`).
- `order_id` é um UUID. `event_id`, `quantity` e `total_tickets` são inteiros até 2147483647.
- Erros de negócio: `{"detail": {"code": "...", "message": "..."}}`. Pedidos inválidos: 422 normal do FastAPI.
- Com vários 409 possíveis, o Order distingue os casos por `detail.code`.

## POST /inventory/reserve

```json
{"order_id": "3f2b8a52-9c1e-4d7a-8f0b-2a6c1d9e4b10", "event_id": 1, "quantity": 2}
```

`quantity` é maior que zero.

| Código | `detail.code` | Situação |
|---|---|---|
| 200 | — | Reserva feita, ou repetição do mesmo `order_id` com os mesmos dados (não volta a descontar) |
| 404 | `EVENT_NOT_FOUND` | Evento sem stock configurado |
| 409 | `INSUFFICIENT_STOCK` | Não há bilhetes suficientes; nada é reservado |
| 409 | `ORDER_ID_CONFLICT` | `order_id` já usado com outro `event_id` ou `quantity` |
| 409 | `ORDER_RELEASED` | `order_id` já libertado; não pode voltar a reservar |
| 422 | — | Pedido inválido |
| 503 | `INVENTORY_UNAVAILABLE` | Base de dados indisponível ou ocupada |

Resposta 200:

```json
{"order_id": "3f2b8a52-9c1e-4d7a-8f0b-2a6c1d9e4b10", "event_id": 1, "quantity": 2, "status": "RESERVED"}
```

Uma recusa por falta de stock não fica registada: repetir o mesmo pedido mais tarde pode ter sucesso se entretanto houver libertações.

## POST /inventory/release

```json
{"order_id": "3f2b8a52-9c1e-4d7a-8f0b-2a6c1d9e4b10"}
```

Responde 200 em todos os casos válidos:

```json
{"order_id": "3f2b8a52-9c1e-4d7a-8f0b-2a6c1d9e4b10", "status": "RELEASED"}
```

- Reserva ativa: devolve os bilhetes ao stock e marca a reserva como libertada.
- Já libertada: não altera nada.
- `order_id` desconhecido: não altera o stock, mas regista-o como libertado. Um `reserve` atrasado com esse `order_id` recebe `ORDER_RELEASED`, para não deixar bilhetes presos.

Também pode responder 422 ou 503.

## GET /inventory/{event_id}

200:

```json
{"event_id": 1, "total_tickets": 20, "available_tickets": 18}
```

404 `EVENT_NOT_FOUND` se o evento não tiver stock configurado. 503 `INVENTORY_UNAVAILABLE` se a base de dados falhar.

## POST /inventory/stock

```json
{"event_id": 1, "total_tickets": 20}
```

Define o stock de um evento e responde 200 com o mesmo corpo do GET. `total_tickets` pode ser zero. Responde 503 `INVENTORY_UNAVAILABLE` se a base de dados falhar.

**É uma reposição completa:** `total_tickets` e `available_tickets` passam ao novo valor e as reservas ativas desse evento são apagadas. Os `order_id` já libertados continuam recusados. Serve para carregar dados e preparar testes; não usar com vendas em curso. Depois de uma reposição, um `release` de uma reserva apagada não devolve bilhetes.

## Falhas e repetições (para o Order)

Num 503, num timeout ou numa ligação perdida, o resultado é **desconhecido**: a operação pode ter sido aplicada. `reserve` e `release` são idempotentes por `order_id`, por isso o Order pode repetir com o mesmo `order_id`. Para desistir de uma reserva de resultado desconhecido, basta chamar `release`.

Quando `reserve` responde 404 ou 409 não há nada para compensar.

## GET /metrics

Formato Prometheus.

| Métrica | Tipo | Labels |
|---|---|---|
| `inventory_requests_total` | Counter | `method`, `route`, `http_status` |
| `inventory_request_duration_seconds` | Histogram | `method`, `route` |
| `inventory_available_tickets` | Gauge | `event_id` |

`route` é o modelo da rota (por exemplo `/inventory/{event_id}`), não o caminho pedido; caminhos sem rota ficam em `unmatched`. Os scrapes a `/metrics` não são contados. O gauge de stock é lido da base em cada scrape; se essa leitura falhar, fica sem valores e as restantes métricas mantêm-se.

## Por confirmar com o grupo

- Timeouts e número de tentativas do Order ao chamar o Inventory.
- Quem chama `POST /inventory/stock` no cluster, já que o k6 não chega ao Inventory.
- O enunciado pede 980 compensações no teste k6, mas uma reserva recusada não cria nada para libertar.
