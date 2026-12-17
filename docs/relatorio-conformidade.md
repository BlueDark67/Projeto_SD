# Relatório de conformidade com os enunciados (Parte I e Parte II)

Data da verificação: 16/12/2026. Duas rondas: a primeira sobre `7ffb065` (ramo `fix/saga-payment-lookup-compensation`) e a segunda, que prevalece, sobre `main` em `274e437`, já com a correção do PR #19.
Ambiente: testes unitários locais, Docker Compose com uma stack nova e volumes novos por suite, em Docker Desktop (7,4 GiB de RAM), e resultados da CI.

Legenda: ✅ verificado · ⚠️ parcial ou inconclusivo · ❌ falha reproduzida · ⏳ não verificado.

## 1. Resumo

| Área | Estado |
|---|---|
| Testes unitários (5 serviços) | ✅ 340 testes passam; o Catalog não tem testes |
| Parte I no Compose (suite `part1`, k6) | ✅ todos os limiares passaram, nas duas rondas |
| Saga com 1 000 VUs e 20 bilhetes | ✅ após as correções de 17/12 (§3.1.1): 5/5 em stacks novas; antes falhava 1 em 2 a 1 em 4 (Compose e CI). Falta confirmar na CI |
| Circuit breaker (comportamento) | ✅ abre, passa a semi-aberto e fecha; 3 364 fallbacks e 0 compensações falhadas |
| Circuit breaker (k6 a 50 pedidos/s) | ❌ falha na linha de base, antes de qualquer injeção de falhas: o Order não sustenta 50 pedidos/s nesta máquina |
| Kubernetes local (docker-desktop) | ⏳ cluster desligado durante a verificação |
| Cluster global | ⏳ sem contexto `kubectl`; só analisados os manifestos |
| Raft (opcional) | ⏳ não verificado; não há código nem métricas `raft_*` no código analisado |

## 2. Resultados dos testes

### Testes unitários

| Serviço | Comando | Resultado |
|---|---|---|
| payment | `unittest discover` | 109 passam |
| notification | `unittest discover` | 15 passam |
| inventory | `unittest discover` | 46 passam |
| order | `pytest` | 142 passam |
| api-gateway | `pytest` | 28 passam |
| catalog | n/a | sem testes (lacuna) |

### k6 no Compose (uma stack nova por suite)

| Suite | Ronda 1 (`7ffb065`, stacks seguidas) | Ronda 2 (`274e437`, stack nova por suite) |
|---|---|---|
| `saga` | ❌ saída 107, ver 3.1 | ✅ saída 0: 20 confirmadas, 980 compensadas, `persisted_state` 1 000/1 000, `http_req_failed` 0 % |
| `part1` | ✅ events 8 058/8 058; orders 16/16; queue_burst 1 172/1 172; rate_limit 2/2 | ✅ events 7 961/7 961; orders 16/16; queue_burst 1 171/1 171; rate_limit 2/2; `http_req_failed` 0 % |
| `resilience` `latency` | ❌ saída 99 | ❌ saída 99, ver 3.2 |
| `resilience` `errors` | ❌ saída 100 (`setup()` excedeu 60 s) | ❌ saída 99, ver 3.2 |

Na ronda 1 as suites correram na mesma stack. A ronda 2 repetiu-as cada uma numa stack nova, como pede o README.

## 3. Falhas e pontos em aberto

### 3.1 Saga: era intermitente, corrigida em 17/12 (ver 3.1.1)
Ronda 2 (`274e437`, stack nova, `SUITE=saga`): 20 confirmadas, 980 compensadas, `persisted_state` 1 000/1 000, `http_req_failed` 0 %, sem erros nos registos do Order. Latência: sagas bem-sucedidas 1 min 3 s; compensadas em média 34,9 s (p95 1 min 1 s). A latência HTTP inclui a espera em fila (o Order admite 20 checkouts em curso por evento).

A mesma suite falhou antes, no código de `7ffb065` (igual no Order):
- Ronda 1 no Compose: `persisted_state` 713/1 000, 287 respostas 503 «unexpected», 0 confirmadas, 713 compensações, e «Event 100 must have zero available tickets» no `teardown`.
- CI, execução `49915055901` (`main`, 16/12 21:57): 19 confirmadas, 1 rejeitada, `persisted_state` 999/1 000. A execução de 18:46 tinha passado.

Total: 2 falhas e 2 sucessos entre CI e Compose. **A causa foi determinada depois (§3.1.1).** Texto original da ronda 2: Na ronda 1 não recolhi os registos do Order, por isso não sei explicar os 503. O README já diz que o Order satura sob carga elevada, o que é coerente mas não está provado. Responsável: Order (equipa).

Esta falha **não é** a Saga presa que foi corrigida (reconciliação por consulta ao Payment). O k6 usa recusas definitivas (422), que compensam diretamente. Item aberto já conhecido: o enunciado fala em 980 «compensações», mas uma reserva recusada por falta de stock não tem nada para libertar.

### 3.1.1 Diagnóstico e correção da intermitência (17/12)

Investigação com logs completos de ~35 execuções do Saga em stacks novas. Havia **três causas** combinadas:

1. **Payment: escritas SQLite concorrentes.** Com 20 escritores (limite de checkouts por evento) o *busy handler* do SQLite não é justo: um pedido ao Payment chegou a esperar 3 s (teste local: pior caso 3,0 s, média 300 ms). O circuit breaker do Order abre após 3 chamadas consecutivas acima de 2 s e as restantes compras (incluindo as 20 vencedoras) falhavam sem chamar o Payment. **Correção:** `threading.Lock` à volta das transações de escrita (`payment/repositories/payments_repository.py`); pior caso 0,33 s, débito de 64 para 110 pagamentos/s.
2. **Order: falso 409.** O Order limita 20 checkouts por evento, mas uma compra confirmada liberta a vaga e mantém o bilhete; uma nova reserva podia chegar com 20/20 bilhetes retidos por Sagas que ainda iam compensar (19 confirmadas + 1 `Insufficient stock`). **Correção:** com 409 `INSUFFICIENT_STOCK` e outras Sagas do evento em curso, o Order espera que uma termine e repete a reserva (`STOCK_WAIT_SECONDS`); só devolve 409 sem Sagas pendentes.
3. **k6: leitura do estado durante o burst.** A leitura aos +30 s caía sobre as últimas Sagas e, em conjunto com a causa 1, abria o circuito. **Correção:** `k6/saga.js` lê só aos +60 s (o burst esgota em 30-40 s; antes 70-90 s). Interrogar o `/metrics` do Order a partir de 1000 VUs foi testado e descartado (excede o timeout).

Descartado com evidência: Catalog (sem erros), SQLite síncrono no event loop (17-30% do loop), limite de concorrência no Payment (`f465d0b`, não ajudou), `CB_LATENCY_THRESHOLD=4`, e atrasar a leitura sem corrigir o Payment.

**Resultado:** Saga 5/5 em stacks novas (20 confirmadas, 980 compensadas, 0 rejeitadas, `persisted_state` 1000/1000, circuito nunca abriu); antes, 1 em 4 a 1 em 2 falhava. Testes unitários: Order 156, Payment 111. Limite: só medido no Docker Desktop local; a CI e o cluster não foram reexecutados.

### 3.2 Circuit breaker: funciona, mas o k6 a 50 pedidos/s falha na linha de base ❌
O comportamento do circuito está confirmado no Prometheus. Em stack nova, nas duas execuções, `circuit_breaker_state` passou de fechado (0) a aberto (1), alternou com semi-aberto (2) durante a degradação e voltou a fechado (0):

| Execução | Estados (segundos desde o início da janela, que inclui o `setup`) | Fallbacks | Compensações falhadas |
|---|---|---|---|
| `latency` | aberto aos 75 s; fechado aos 190 s; reabre aos 215 s e aos 260 s; fechado aos 275 s | 3 364 | 0 |
| `errors` | aberto aos 65 s; fechado aos 210 s; reabre aos 270 s; fechado aos 290 s | 3 421 | n/a |

Com `errors`, o `payment_client_requests_total` regista 2 970 respostas 201 e 43 respostas 500.

**Mesmo assim os dois testes falham**, e falham logo na fase `baseline`, antes de injetar qualquer falha:
- `latency`: confirmações na linha de base 61 % (1 529 de 2 507); `http_req_duration` p95 de 30 s (o limite do pedido); 4 006 iterações perdidas; 7 871 respostas inesperadas.
- `errors`: 52 % (1 235 de 2 366); 4 156 iterações perdidas; 8 061 respostas inesperadas.

Leitura: o Order não sustenta 50 pedidos/s nesta máquina (cerca de 68 % de CPU depois do teste; o registo mostra «Outbox dispatch timed out»). Em `latency` o circuito também volta a abrir depois da reposição do Payment (aos 215 s e 260 s), com 162 timeouts nas chamadas ao Payment, o que é consistente com o Order saturado e não com o Payment. É a limitação já descrita no README («o Order satura acima de 25/s»). O README regista uma execução de 15/12 que passou todos os limiares com o Order limitado a 2 CPUs; **não consegui reproduzi-la aqui**.
Responsável: Order e k6 (equipa). Não é falha do circuit breaker em si.

### 3.3 Estado da CI e das imagens
- Última execução em `main` antes do PR #19 falhou (21:57), ver 3.1. As execuções do PR #19 (22:22 a 22:24) terminaram com sucesso; **não verifiquei se o passo k6 correu** nessas execuções.
- A correção da Saga presa está em `main` (verificado no GitHub às 22:37 UTC): `saga_recovery.py` liberta a reserva quando a consulta ao Payment devolve `FAILED` ou `NOT_FOUND`, e `PROCESSING` continua a aguardar. Os manifestos `k8s/` e `k8s-global/` em `main` já usam a imagem do Order `sha-3ea2a54…` (o merge do PR #19), em vez de `sha-0baeca2…`. Falta confirmar que o Argo CD sincronizou esta imagem nos clusters, o que não pude verificar (3.4 e secção 6).

### 3.4 Cluster global
`k8s-global/` não tem pastas `rabbitmq/` nem `prometheus/`, e `monitoring/` só tem `servicemonitors.yaml`. O Order e o Notification referem o RabbitMQ. Confirmar com o responsável pelo cluster onde correm. Relevante para o RNF1 da Parte II.

## 4. Parte I

| Requisito | Estado | Evidência |
|---|---|---|
| RF1 consulta de eventos (GET /events, /events/{id}) | ✅ | k6 `events` 8 058/8 058; evento inexistente → 404 |
| RF2 compra com limite de bilhetes | ✅ | k6 `orders`: 201, CONFIRMED; mais de 4 bilhetes → 422 |
| RF3 notificação após a compra | ✅ | `queue_burst` 1 172/1 172; 15 testes do Notification |
| RNF2 `/metrics` em cada serviço | ⚠️ | nomes de métricas confirmados no código; `orders_initiated_total` confirmado no Prometheus; `/metrics` de cada serviço não consultado um a um |
| RNF3 rate limiter com Redis, 429 | ✅ | k6 `rate_limit` 2/2; «burst is rejected with 429» |
| RNF4 CI (compilar, Compose, k6) | ⚠️ | `compose-and-k6` existe, mas falhou a última execução antes do PR #19 |
| RNF4 fases 3+: path filtering, GHCR por SHA, atualização de `/k8s` | ⚠️ | `dorny/paths-filter`, imagens `ghcr.io/…:sha-<git sha>` e atualização de `k8s/` e `k8s-global/` presentes no `ci.yml`; não observei um ciclo completo |
| RNF5 Argo CD sobre `/k8s` | ⚠️ | `application.yaml`: `path: k8s`, `automated`, `prune`, `selfHeal`; estado do cluster não verificado |
| Modelo do Order e estados | ✅ | `PENDING`, `CONFIRMED`, `FAILED` observados; `CANCELLED` não exercitado |
| Dashboards Grafana (RPS, p95/p99, erros, RabbitMQ) | ⏳ | não abertos nesta sessão |
| Ficheiros pedidos (events.json, docker-compose, prometheus.yml, dashboard, load test) | ⚠️ | `docker-compose.yml`, `prometheus.yml`, `k6/load-test.js` existem; dashboard não confirmado |

## 5. Parte II

| Requisito | Estado | Evidência |
|---|---|---|
| RF3 reserva atómica no Inventory antes do pagamento | ⚠️ | 46 testes unitários; sob carga ver 3.1 |
| RF4 Payment simula sucesso e falha | ✅ | 109 testes; 201 e 422 observados |
| RF5 compensação se o pagamento falhar | ⚠️ | `compensations{outcome="success"}` = 4 035, `failed` = 0; correção desta sessão com 4 testes; carga em 3.1 |
| RF6 email após a encomenda | ✅ | ver RF3 da Parte I |
| RNF4 circuit breaker | ⚠️ | abre, semi-aberto e fecha com fallbacks (Prometheus); o perfil k6 a 50 pedidos/s falha na linha de base (3.2) |
| RNF6 Saga orquestrada | ⚠️ | passa em stack nova (20/980); falhou 2 vezes antes (3.1) |
| RNF3 rate limiter nas rotas de reserva | ✅ | ver Parte I |
| RNF7, RNF8 CI e Argo CD | ⚠️ | ver Parte I e 3.3 |
| RNF1 tudo em Kubernetes (local e global) | ⏳ | 3.4; cluster local desligado |
| Só o gateway exposto | ⚠️ | só o Service do gateway é NodePort entre os serviços de aplicação; Grafana e Prometheus também são NodePort |
| Métricas `saga_*`, `circuit_breaker_*`, `payment_*` | ✅ | nomes no código e valores no Prometheus |
| RNF5 Raft (opcional) | ⏳ | não verificado |

## 6. O que não foi verificado

- Kubernetes local: o cluster do docker-desktop estava desligado (`127.0.0.1:6443` recusava ligações). Pods, Services, Argo CD, Job k6 e dashboards por verificar.
- Cluster global: sem contexto `kubectl` nesta máquina.
- Demonstração de atualização automática (commit → CI → etiqueta em `/k8s` → Argo CD).
- O ensaio do circuit breaker com k6 a 50 pedidos/s não chegou à fase de degradação (3.2). Falta repetir com menos carga ou com o Order com mais recursos.
- Raft.
- Cada `/metrics` por serviço e os dashboards do Grafana.
- Consistência entre as bases de dados do Inventory, Payment e Order após a Saga: apenas a que o próprio k6 verifica pelas APIs (ronda 2, passou). Não consultei as bases de dados diretamente.

## 7. Utilização de IA
Claude Code (Opus 5.5 e Sonnet 5.5): análise de conformidade com os enunciados, execução dos testes e redação deste relatório.
