# TicketMEI — API Gateway e Order Service

## Responsabilidade

Implementação do API Gateway, Order Service, Rate Limiter
com Redis e respetivos manifestos Kubernetes.

## 1. Order Service

### Criação de encomendas

O Order reserva os bilhetes no Inventory e solicita o pagamento. Se o pagamento for aprovado, `POST /orders` devolve HTTP 201 com a compra em estado `CONFIRMED`. Os restantes cenários estão descritos no [README](../README.md#order).

### Limite de bilhetes

O máximo de bilhetes por compra é configurado através de:

MAX_TICKETS_PER_ORDER=4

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

O Order consulta o preço base no Catalog e multiplica-o pela quantidade de bilhetes.

### RabbitMQ

A confirmação e o evento `OrderCreated` são guardados na mesma transação SQLite. Se o RabbitMQ estiver indisponível, a compra continua confirmada e o processo de publicação volta a tentar enviar o evento da outbox.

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

O Gateway tem duas réplicas no cluster local e uma no [cluster global](../k8s-global/README.md). O Order usa uma réplica e guarda as compras em SQLite num volume persistente em cada cluster.

## 5. Testes

O [teste de indisponibilidade do RabbitMQ](../order/tests/test_order_failed.py) verifica que a compra permanece confirmada quando a publicação falha. Para executar os testes do Order, consulte as [instruções de testes unitários](../README.md#testes-unitários).

A [verificação de 30/12/2026](verificacao-parte-ii-2026-12-30.md) descreve os resultados das compras, das notificações e do limite por IP nos dois ambientes. O limite funcionou localmente. No cluster global, seis ligações separadas do mesmo cliente chegaram à validação em menos de um segundo.

## 6. Utilização de IA

Foram utilizadas ferramentas de inteligência artificial
como apoio à implementação, explicação de conceitos,
preparação de configurações e criação de testes.

O código foi integrado no projeto e foram realizados
testes funcionais para validar os comportamentos descritos.
