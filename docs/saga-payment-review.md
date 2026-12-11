# Revisão de Payment e Notification para a Saga

Para: Pessoa 1 (orquestrador da Saga no Order). Data: 07/12/2026. Código revisto: `main` em `859a4b1`.

**Resumo:** Payment e Notification não precisam de alterações. Antes de ligar a Saga, o Order precisa de distinguir melhor uma falha de pagamento de um resultado desconhecido.

As conclusões sobre o Order vêm de leitura do código; não correram testes do Order nem um ensaio com a stack. Os 99 testes de Payment e os 15 de Notification passaram.

## Para resolver no Order

### 1. Uma falha de pagamento é tratada como resultado desconhecido

`clients/payment_service.py` lança `TemporaryPaymentError` em qualquer 5xx. Esgotadas as tentativas, `create_order` deixa a compra `PENDING`. Se o circuito abrir a meio, a mesma falha acaba em `FAILED`. Numa Saga, a compra `PENDING` nunca chegaria ao `release`.

Payment já distingue os dois casos ([contrato](payment-api-contract.md)):

| Resposta 500 | Significado |
|---|---|
| Corpo Payment com `"status": "FAILED"` | Tentativa gravada como falhada |
| `{"detail": "Payment storage unavailable"}` | Resultado desconhecido |

O retry com jitter continua a fazer sentido nos dois. A diferença está na decisão depois da última tentativa.

### 2. A reconciliação nunca é executada

`reconcile_pending_orders` (`services/reconciliation.py`) está definida e testada, mas nada a chama. Com a Saga, cada compra `PENDING` fica com bilhetes reservados para sempre.

### 3. Circuito aberto nem sempre significa "não cobrado"

Um timeout no Order não cancela o pedido no Payment: com o atraso de 10 s e timeout de 5 s, o pagamento pode ser aprovado depois. Se entretanto o circuito abrir e o Order fizer `release`, o cliente fica cobrado e sem bilhete.

O enunciado pede libertação e `FAILED` com o circuito aberto. Isso é seguro quando nenhuma chamada ficou sem resposta. **O grupo tem de decidir o caso em que ficou.** Proposta: manter `PENDING` e reconciliar.

### 4. Depois de `FAILED`, não voltar a chamar Payment

Payment aceita uma nova tentativa depois de uma falha, porque o retry precisa disso. Uma chamada tardia para uma compra já libertada podia cobrar sem haver bilhete.

## Proposta de decisão

| Situação | Estado da compra | `release`? |
|---|---|---|
| `reserve` devolve 404 ou 409 | `FAILED`, sem chamar Payment | Não |
| `reserve` sem resposta ou 503 | Repetir `reserve` com o mesmo `order_id`; se desistir, `FAILED` | Sim, se desistir |
| Payment 200/201 `SUCCESS` | `CONFIRMED` | Nunca |
| Última resposta do Payment: 500 `FAILED`, ou 422 | `FAILED` | Sim |
| Circuito aberto antes de qualquer chamada | `FAILED` | Sim |
| Última tentativa sem resposta ou erro de armazenamento (inclui circuito aberto a seguir) | `PENDING`, reconciliar | Não |
| Payment 409 (como hoje) | `PENDING` | Não |

Notas:

- Reconciliar é repetir `POST /payments` com o mesmo `order_id` e montante: devolve 200 se já tinha sucesso; caso contrário faz nova tentativa, com os bilhetes ainda reservados. Uma resposta `FAILED` depois de um timeout é fiável, porque Payment processa um pedido de cada vez por `order_id` (uma réplica, um processo).
- Se `CONFIRMED` não puder ser gravado, ou a publicação falhar, o pagamento já foi feito: não fazer `release`.
- Se o `release` falhar, o Order tem de se lembrar de o repetir (a reconciliação atual só vê `PENDING`). É seguro repetir, porque o `release` é idempotente.
- Para recuperar de um reinício a meio, o Order precisa de gravar o passo da Saga antes de chamar cada serviço.

O contrato do Inventory está em [inventory-api-contract.md](inventory-api-contract.md).

## Payment e Notification

- Payment cobra no máximo uma vez por `order_id`, responde 409 a um montante diferente e mantém as falhas e atrasos simulados (`POST /payments/configure-faults`).
- Notification recebe o que o Order publica (`orders.exchange`, `order.created`, fila `order_created`), e `OrderCreated` só sai depois de `CONFIRMED`. A entrega é pelo menos uma vez: pode haver um email repetido se o Order parar logo após publicar.

## Em aberto para o teste k6 da Saga

- O enunciado pede 20 sucessos e 980 compensações, mas uma reserva recusada não tem nada para libertar. Confirmar com o docente o que conta como compensação.
- O Gateway está limitado a 5 pedidos por 60 s (Compose e Kubernetes), o que bloqueia 1000 utilizadores virtuais.

## Estado em 11/12/2026

Estes pontos foram tratados no Order e no Payment (revisão do código em `main`, `8ed5735`):

| Ponto | Resolução |
|---|---|
| 1. Falha de pagamento tratada como desconhecida | Um 500 com `status: FAILED` (depois da última tentativa) liberta a reserva e a compra passa a `FAILED`. Um erro de armazenamento do Payment continua `PAYMENT_UNKNOWN`. |
| 2. Reconciliação nunca executada | O worker da Saga resolve `PAYMENT_UNKNOWN` e `PAYMENT_PENDING` parados com o novo `GET /payments/orders/{order_id}` ([contrato](payment-api-contract.md)), sem repetir o `POST`. |
| 3. Circuito aberto nem sempre significa «não cobrado» | Só o circuito aberto sem nenhuma chamada nesta invocação liberta e devolve o 503 do enunciado. Um timeout seguido de circuito aberto continua `PAYMENT_UNKNOWN`, sem `release`, até a consulta decidir. |
| 4. Não voltar a chamar Payment depois de `FAILED` | Mantido: a reconciliação só consulta (GET). |
| `reserve` sem resposta: repetir e, se desistir, `FAILED` + `release` | `RESERVATION_UNKNOWN` há mais de `SAGA_RESERVATION_GIVE_UP_SECONDS` (300 s) é libertada. |

`NOT_FOUND` na consulta liberta a reserva, o que assume que nenhum `POST` atrasado ainda chega ao Payment; por isso a reconciliação só atua depois de `SAGA_RESERVATION_RECOVERY_GRACE_SECONDS` (60 s), superior ao tempo máximo de uma chamada com retries. 
### Ensaio com a stack (11/12/2026)

Compose com `redis`, `rabbitmq`, `catalog`, `inventory`, `payment`, `order`, `notification` e `api-gateway`, imagens reconstruídas a partir da branch `feature/saga-payment-recovery`. Pedidos diretos ao Order (`:8002`), evento 1 com 20 bilhetes, 2 bilhetes por compra, sem passar pelo Gateway nem pelo k6. 20 verificações, todas aprovadas.

| Cenário | Resultado |
|---|---|
| Caminho feliz | `201 CONFIRMED`; stock 20 → 18; Payment `SUCCESS` na consulta. |
| Falha gravada (`error_rate=1`) | `502`, compra `FAILED`; stock reposto; Payment `FAILED` na consulta. |
| Circuito aberto | `503` com `{"error": "Payment system unavailable, try again later"}`; stock reposto. |
| Sem stock | `409`, compra `FAILED`; Payment `NOT_FOUND` (nunca foi chamado). |
| Timeout (`delay_seconds=10`) | `503 Payment result unknown`, compra `PENDING`, bilhetes retidos. Aos 73 s a consulta devolveu `SUCCESS`: compra `CONFIRMED`, stock mantido e email enviado pelo Notification. |
| Payment parado | `503`, compra `PENDING`, bilhetes retidos. Com o Payment de volta, a consulta devolveu `NOT_FOUND`: aos 69 s a compra passou a `FAILED`, stock reposto e sem cobrança. |

No fim, o Order expunha `saga_transactions_initiated_total` 16, `success_total` 6, `aborted_total` 10 e `saga_compensations_executed_total{outcome="success"}` 7 (nenhuma com `failed`), sem erros inesperados no log.

**Não verificado:** teste k6 (incluindo os 20 sucessos e as 980 compensações com 1000 VUs), Kubernetes e Argo CD, falhas do próprio Inventory (reserva desconhecida e abandono aos 300 s, só com testes unitários) e a corrida de um `POST` atrasado que chegue ao Payment depois de a consulta devolver `NOT_FOUND`.
