# TicketMEI — API Gateway e Order Service

## Responsabilidade

Implementação do API Gateway, Order Service, Rate Limiter
com Redis e respetivos manifestos Kubernetes.

## 1. Order Service

### HTTP 202 Accepted

O endpoint POST /orders devolve HTTP 202 quando a compra
é aceite para processamento assíncrono.

### Limite de bilhetes

O máximo de bilhetes por compra é configurado através de:

MAX_TICKETS_PER_ORDER=10

Pedidos que ultrapassem este limite devolvem HTTP 422.

### Modelo Order

O modelo inclui:

- order_id
- customer_id
- event_id
- quantity
- email
- created_at
- total_amount
- status

Estados suportados:

- PENDING
- CONFIRMED
- CANCELLED
- FAILED

O preço utilizado na demonstração é configurado através
de TICKET_PRICE_EUR, com valor provisório de 10.00.

### RabbitMQ

Após a criação de uma compra, o serviço publica um evento
OrderCreated na fila definida por RABBITMQ_QUEUE.

Se a publicação falhar, a compra assume o estado FAILED
e o serviço devolve HTTP 503.

## 2. API Gateway

O Gateway encaminha os pedidos para os serviços internos.

Em Docker Compose:

CATALOG_URL=http://catalog:8001
ORDER_URL=http://order:8002

## 3. Rate Limiter

O endpoint POST /orders utiliza um Rate Limiter com Redis.

Configuração:

REDIS_URL=redis://redis:6379/0
RATE_LIMIT_REQUESTS=5
RATE_LIMIT_WINDOW_SECONDS=1

O Redis guarda os contadores partilhados.

O limite é implementado através de um script Lua que
executa as operações de forma atómica.

Quando o limite é excedido, o Gateway devolve HTTP 429
com o cabeçalho Retry-After.

A identificação inicial dos pedidos utiliza o IP observado
pelo Gateway. A utilização atrás de proxies requer
configuração adequada da identificação do cliente.

## 4. Kubernetes

Foram criados os seguintes manifestos:

- k8s/gateway/deployment.yaml
- k8s/gateway/service.yaml
- k8s/order/deployment.yaml
- k8s/order/service.yaml

O Gateway está configurado com duas réplicas.

O Order utiliza uma réplica, uma vez que atualmente
armazena as compras em memória.

O funcionamento completo depende de RabbitMQ, Redis
e dos restantes serviços de infraestrutura no cluster.

## 5. Testes realizados

### Docker Compose

- POST /orders válido: HTTP 202 — PASSOU
- Compra com 11 bilhetes: HTTP 422 — PASSOU
- Teste histórico com a janela anterior de 60 segundos: HTTP 429 — PASSOU
- Publicação OrderCreated no RabbitMQ — PASSOU
- Notification registou order_id e SENT — PASSOU
- Redis PING — PONG
- Prometheus: 6/6 targets UP

### Teste automático

Ficheiro:

order/tests/test_order_failed.py

Comando:

cd order
py -m pytest tests/test_order_failed.py -v

Resultado:

1 passed

O teste simula uma falha na publicação RabbitMQ e
confirma HTTP 503 e estado FAILED.

### Kubernetes

- Namespace ticketmei criado
- Imagens Gateway e Order importadas
- Gateway: 2/2 réplicas Running
- GET /: HTTP 200
- GET /metrics: HTTP 200

Pendente de integração:
- Fluxo completo de compra em Kubernetes
- Validação do Rate Limiter entre duas réplicas
- Integração com Prometheus, GHCR e ArgoCD

## 6. Utilização de IA

Foram utilizadas ferramentas de inteligência artificial
como apoio à implementação, explicação de conceitos,
preparação de configurações e criação de testes.

O código foi integrado no projeto e foram realizados
testes funcionais para validar os comportamentos descritos.
