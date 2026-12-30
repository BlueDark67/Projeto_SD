# Contrato HTTP — Order → Payment

O [Payment](../README.md#payment) está integrado no [Order](../README.md#order). Este documento conserva as decisões iniciais de 17/11/2026 e o histórico de implementação. Consulte o [controlador](../payment/controller/payments_controller.py) para os endpoints atuais.

O enunciado exige o modelo Payment e a simulação de pagamentos. Os formatos monetários, códigos HTTP e regras de repetição abaixo são decisões propostas para o projeto. O sucesso representa uma cobrança simulada, sem movimento de dinheiro real.

## Estado da implementação — etapa 11

POST /payments implementado em Payment para sucesso simulado com SQLite: 201 no sucesso inicial, 200 na repetição sequencial, 409 no conflito de montante e 422 em pedido inválido. Erros de armazenamento devolvem 500 com `{"detail": "Payment storage unavailable"}`. Os modelos estão no OpenAPI. Validados 40 testes, incluindo concorrência/cancelamentos, e o fluxo com Uvicorn real: 20 pedidos iguais simultâneos produziram um 201 e dezanove 200 com o mesmo pagamento; reinício recuperou o resultado original.

A configuração de falhas em memória foi acrescentada na etapa 7, com 51 testes aprovados e verificação Uvicorn real. A etapa 8 aplica error_rate às novas tentativas, persiste FAILED/SUCCESS e devolve 500/FAILED ou 201/SUCCESS. São 63 testes aprovados e fluxo Uvicorn real verificado. A etapa 9 aplica delay_seconds com asyncio.sleep, sem bloquear o event loop, com 75 testes aprovados e verificação real de dez segundos. Coordenação por compra e cancelamentos implementada: pedidos iguais aguardam o lock sem novo timeout interno e recuperam o sucesso com 200; operações SQLite já agendadas terminam antes de propagar cancelamento e libertar o lock. Garantia limitada a uma réplica e um processo. As regras completas abaixo permanecem o contrato alvo. A integração com Order e a aprovação externa do grupo não foram realizadas nesta etapa.

## Métricas HTTP — etapa 10

GET /metrics devolve HTTP 200 em texto Prometheus, com Content-Type definido por CONTENT_TYPE_LATEST. Usa generate_latest sobre um CollectorRegistry próprio de cada aplicação, criado na factory e guardado em app.state.metrics; não usa o registry global nem consulta SQLite ou locks de compras no scraping.

O Counter payment_requests_total tem apenas a label http_status. As séries 200, 201, 409, 422 e 500 começam a zero. A biblioteca também pode expor payment_requests_created, auxiliar do Counter. O histograma de duração foi acrescentado na etapa 11, conforme descrito abaixo.

Exemplo depois de uma resposta de cada código:

```text
# HELP payment_requests_total Total HTTP POST /payments requests by response status
# TYPE payment_requests_total counter
payment_requests_total{http_status="200"} 1.0
payment_requests_total{http_status="201"} 1.0
payment_requests_total{http_status="409"} 1.0
payment_requests_total{http_status="422"} 1.0
payment_requests_total{http_status="500"} 1.0
```

Conta todos os POST no caminho exato /payments, incluindo recuperação de sucesso, conflito de montante e validação. Mede pedidos HTTP, não compras únicas ou tentativas SQLite. Falha simulada e erro técnico partilham a série 500. Não inclui identificadores de compras, emails ou outros labels de cardinalidade variável.

Exclui GET /metrics, configuração de falhas (válida ou inválida), identificação, documentação, rotas inexistentes e métodos diferentes. POST /payments/ com redirecionamento não conta; o POST subsequente ao caminho canónico conta normalmente. Scraping repetido não altera os valores.

O middleware ASGI puro incrementa uma vez ao observar http.response.start. Pedidos ainda em espera não contam até iniciar resposta. Erro inesperado antes da resposta incrementa 500 e é propagado para o tratamento padrão. Erros após início não contam novamente. Cancelamento antes do início não inventa 500 ou 499; depois do início mantém a contagem já feita. Um timeout no cliente não implica cancelamento no servidor.

Os contadores pertencem à aplicação/processo, não à base: nova aplicação começa a zero mesmo usando pagamentos persistidos anteriores. Aplicações criadas no mesmo processo não misturam valores nem provocam colisões de registo. Reiniciar apenas o lifespan do mesmo objeto de aplicação não cria outro registry. A configuração de scraping Prometheus e dashboards será integrada com a Pessoa 3.

Validação: 89 testes aprovados (75 anteriores + 14 novos). Incluem cada status, duplicados, erros técnicos/simulados, cancelamentos antes/depois de início, erro inesperado, exclusões, redirecionamento, concorrência, scraping durante atraso e isolamento. Uvicorn real confirmou os códigos 200/201/409/422/500 com um incremento em cada série, Content-Type correto e scraping/configuração sem alteração do contador. Processo temporário encerrado e base temporária removida.

## Duração dos pedidos — etapa 11

payment_processing_duration_seconds é um Histogram em segundos, sem labels adicionais. Mede todos os POST /payments desde a entrada no middleware até ao início dos headers HTTP, com perf_counter. Inclui validação, espera pelo lock, consultas/escritas SQLite e atraso artificial; inclui também repetições 200, conflitos 409, validação 422 e falhas 500. Não mede apenas tentativas novas nem a transmissão do corpo da resposta.

Usa o mesmo registry e âmbito do Counter: configuração, scraping, restantes rotas/métodos e redirecionamento ficam excluídos. Counter e histograma são atualizados juntos numa operação síncrona sem await. Após terminarem os pedidos, _count corresponde à soma de payment_requests_total. Pedidos ainda em espera não produzem observação. Cancelamento antes da resposta não observa; erro inesperado antes da resposta observa uma vez juntamente com 500. Erro/cancelamento depois de iniciada a resposta não duplica a observação.

Buckets explícitos em segundos:

```text
0.005, 0.01, 0.025, 0.05, 0.075, 0.1,
0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10,
15, 30, 60, +Inf
```

Limites acima de 10 s distinguem o atraso de dez segundos acrescido de processamento. Valores superiores a 60 s continuam no bucket +Inf. GET /metrics expõe payment_processing_duration_seconds_bucket (apenas label automática le), _count e _sum; a biblioteca também pode expor _created. Contagem, soma e buckets começam a zero numa nova aplicação, sem alterar pagamentos persistidos. Não é necessário configurar outro endpoint ou dependência.

Exemplo de média de duração em segundos, para integração futura pela Pessoa 3:

```promql
rate(payment_processing_duration_seconds_sum[5m])
/
rate(payment_processing_duration_seconds_count[5m])
```

Exemplo de percentil 95 agregado por buckets:

```promql
histogram_quantile(
  0.95,
  sum by (le) (
    rate(payment_processing_duration_seconds_bucket[5m])
  )
)
```

Validação da etapa 11: 99 testes aprovados (89 anteriores + 10 novos), com relógio controlado e sem esperas reais longas na suite. Cobrem buckets/labels, soma/contagem, códigos HTTP, exclusões, erro técnico/inesperado, concorrência, atraso artificial, espera por lock, scraping durante espera, isolamento e cancelamentos. Uvicorn real com atraso 0,2 s observou SUCCESS em 0,219774 s e FAILED em 0,222743 s; _count=2 e _sum=0,442517 s, alinhados com o Counter e com buckets cumulativos. Reposição e scraping não alteraram as observações. São medições locais, não garantias de latência. Servidor temporário encerrado e base temporária removida.

## Configuração dinâmica de falhas e atrasos

O parâmetro de consulta opcional `declines=N` simula N recusas definitivas no processo atual. Por exemplo, `POST /payments/configure-faults?declines=980` com `{"error_rate":0,"delay_seconds":0}` recusa as próximas 980 tentativas novas. Cada recusa grava FAILED antes de responder HTTP 422 com `{"detail":"Payment declined"}`. O Order pode compensar sem repetir a cobrança. Pedidos idempotentes que recuperam um sucesso anterior não consomem recusas. A próxima configuração sem `declines` cancela as recusas restantes. O teste pressupõe um único processo Payment sem tráfego de terceiros.

`POST /payments/configure-faults` substitui os dois campos obrigatórios e devolve HTTP 200 com o snapshot aplicado, sem envelope adicional:

```json
{
  "error_rate": 0.8,
  "delay_seconds": 10.0
}
```

`error_rate` é um número finito entre 0 e 1: 0.8 significa 80%, seguindo ERROR_RATIO do k6 e as taxas fracionárias dos dashboards. `delay_seconds` é um número finito não negativo em segundos, incluindo frações, sem limite máximo arbitrário.

Aceitar números JSON inteiros ou decimais. Rejeitar strings, booleanos, null, campos adicionais, valores não finitos e valores fora dos intervalos com 422, sem alterar o estado anterior. O detalhe do erro mantém o formato FastAPI; valores não finitos são representados como texto para garantir JSON válido.

Reposição sem reinício: enviar `{"error_rate": 0, "delay_seconds": 0}`. Não há atualização parcial nem GET de configuração; a resposta mostra o snapshot aplicado pelo próprio pedido, que pode ser substituído posteriormente.

O gestor pertence ao PaymentsService da aplicação: começa a zero, substitui uma referência completa sem await e preserva snapshots anteriores imutáveis. Aplicações distintas têm estados independentes. Reiniciar repõe a configuração a zero, preservando pagamentos SQLite. Configurar não escreve na base nem adquire locks por compra. Não há estado global de módulo ou encaminhamento pelo Gateway.

**error_rate e delay_seconds são aplicados às novas tentativas.** A tentativa nova obtém um snapshot depois de adquirir o lock e excluir sucesso anterior; mudanças posteriores não afetam essa tentativa. Pedidos ainda à espera usam a configuração vigente quando começarem. Recuperações de sucesso não consultam a configuração nem sorteiam novamente.

Quando as recusas definitivas terminam, aplica-se a taxa de erros técnicos. Com taxa zero a tentativa tem SUCCESS e com taxa um tem FAILED. Entre zero e um o serviço usa random.random e falha se o valor sorteado for inferior a error_rate.

Cada tentativa concluída recebe UUID e timestamp UTC próprios e só é devolvida após commit. Uma falha técnica simulada por error_rate devolve HTTP 500 com os cinco campos Payment diretamente. Erro de armazenamento devolve HTTP 500 com detail="Payment storage unavailable".

Repetir após FAILED permite outra tentativa, preservando o histórico e o montante associado. Depois de um SUCCESS, repetições devolvem sempre o original com 200, mesmo a 100% de erros. Alterar o montante após falha ou sucesso continua a devolver 409. O atraso aplica-se a SUCCESS e FAILED, antes de gerar processed_at e gravar a tentativa. Repor os dois campos a zero não encurta esperas em curso. Cancelar a espera não guarda resultado final; preserva a associação e liberta o lock para retry. Um timeout do cliente não implica necessariamente cancelamento. Operações SQLite já agendadas continuam protegidas até terminar. Os testes verificam que outras compras e a configuração continuam disponíveis durante a espera.

## Pedido: POST /payments

Comunicação HTTP síncrona e interna: Order chama Payment; o cliente externo continua a usar o API Gateway. A porta e o endereço interno serão definidos com a infraestrutura. Pedido e respostas de aplicação usam `Content-Type: application/json`.

```http
POST /payments
Content-Type: application/json
```

```json
{
  "order_id": "2eea88a3-0546-4507-bfd8-937410f94975",
  "amount": "40.00"
}
```

| Campo | Tipo JSON | Regra |
|---|---|---|
| `order_id` | string | UUID da compra, gerado por Order; obrigatório e igual em todas as tentativas da compra. |
| `amount` | string | Valor em euros, positivo, com exatamente duas casas decimais e ponto como separador; obrigatório. |

Order envia o seu `total_amount` calculado com `Decimal`, serializado como string com duas casas decimais. Payment não consulta Catalog nem recalcula o preço. Interpretar o valor com aritmética decimal, sem conversão intermédia para float.

Para `amount`, aceitar apenas o formato `^(0|[1-9][0-9]*)\.[0-9]{2}$`, com valor superior a zero. Exemplos válidos: `"0.01"`, `"10.00"`, `"40.50"`. Rejeitar números JSON, zero, negativos, espaços, vírgulas, notação exponencial e casas decimais em falta ou em excesso.

Rejeitar campos adicionais. Não enviar email, quantidade, dados bancários, estado do pagamento ou configuração de falhas. Pedido inválido devolve `422` e não cria uma tentativa nem associa montante ao `order_id`.

## Respostas

### Primeiro processamento bem-sucedido — HTTP 201 Created

```json
{
  "id": "e661f2c1-e20b-47ce-b75f-cebef65bbdf8",
  "order_id": "2eea88a3-0546-4507-bfd8-937410f94975",
  "amount": "40.00",
  "status": "SUCCESS",
  "processed_at": "2026-11-17T15:30:00Z"
}
```

| Campo | Tipo JSON | Significado |
|---|---|---|
| `id` | string UUID | Identificador da tentativa efetivamente processada, gerado por Payment. |
| `order_id` | string UUID | Identificador recebido de Order. |
| `amount` | string | Montante recebido, com duas casas decimais, em euros. |
| `status` | string | `SUCCESS` ou `FAILED`. |
| `processed_at` | string | Instante de conclusão do processamento em UTC, formato RFC 3339. |

Todos os cinco campos são obrigatórios e não nulos. Payment emite timestamps terminados em `Z`, podendo incluir frações de segundo. Order deve interpretar o timestamp como data/hora, sem exigir um número fixo de casas na fração.

### Compra anteriormente paga — HTTP 200 OK

Devolver exatamente o objeto Payment do sucesso original: mesmos `id`, `order_id`, `amount`, `status` e `processed_at`. Não criar uma tentativa, não voltar a cobrar e não reaplicar falhas ou atrasos artificiais.

O `200` permite a Order recuperar um sucesso cuja resposta anterior se perdeu. A ausência de um novo `201` não representa uma falha.

### Falha simulada — HTTP 500 Internal Server Error

```json
{
  "id": "36d4f14f-69ba-4c19-8043-46e09d4e7b57",
  "order_id": "2eea88a3-0546-4507-bfd8-937410f94975",
  "amount": "40.00",
  "status": "FAILED",
  "processed_at": "2026-11-17T15:30:00Z"
}
```

A tentativa concluiu com falha e não produziu cobrança simulada bem-sucedida. Uma nova tentativa para a mesma compra e montante é permitida e pode ter sucesso. O HTTP `500` permite reproduzir o cenário de degradação previsto no enunciado.

Erros internos inesperados também podem devolver `500`, sem um objeto Payment válido. Order deve tratá-los como falhas técnicas: não assumir recusa definitiva nem ausência de cobrança. Não depender de um formato específico do corpo desses erros.

### Montante diferente para a mesma compra — HTTP 409 Conflict

```json
{
  "detail": {
    "code": "PAYMENT_AMOUNT_CONFLICT",
    "message": "A different amount is already associated with this order_id"
  }
}
```

Aplica-se depois de qualquer tentativa válida, incluindo uma tentativa falhada. Não executar nova tentativa nem substituir o montante associado à compra.

### Pedido inválido — HTTP 422 Unprocessable Entity

Usar o formato padrão de validação FastAPI: objeto com `detail` contendo a lista de erros. Pode abranger campos em falta, UUID inválido, montante inválido, tipos errados e campos adicionais. Não fixar mensagens textuais ou campos auxiliares de validação que possam variar entre versões; o cliente depende do código `422`.

### Resumo

| Situação | HTTP | Resultado |
|---|---|---|
| Nova tentativa bem-sucedida | `201` | Payment com `SUCCESS` |
| Repetição após sucesso | `200` | Payment original com `SUCCESS` |
| Falha simulada | `500` | Payment com `FAILED` |
| Recusa definitiva simulada | `422` | `Payment declined`, tentativa `FAILED` persistida |
| Erro técnico inesperado | `500` | Corpo sem garantia de formato Payment |
| Montante em conflito | `409` | Erro `PAYMENT_AMOUNT_CONFLICT` |
| Pedido inválido | `422` | Erro de validação FastAPI |

## Repetições, concorrência e timeouts

- `order_id` é a referência de idempotência. Não exigir um header de idempotência adicional.
- A primeira tentativa válida associa o montante à compra. A associação não é alterada por falhas simuladas. Pedidos inválidos não a criam.
- Após `SUCCESS`, todas as repetições válidas com o mesmo montante devolvem o pagamento original com `200`. O sucesso é definitivo para efeitos de deduplicação.
- Após `FAILED`, permitir novo processamento para o mesmo `order_id` e montante. Cada tentativa efetivamente processada recebe novo `id` e novo instante de conclusão; não reutilizar o identificador da tentativa falhada.
- Coordenar atomicamente os pedidos simultâneos para uma compra, processando uma tentativa de cada vez. Reavaliar o resultado existente antes de iniciar a seguinte: após sucesso, os restantes devolvem esse resultado; após falha, uma tentativa seguinte pode ser processada.
- Pedidos simultâneos com montantes diferentes não podem criar duas associações. O que estabelecer primeiro a associação válida fixa o montante; o outro devolve `409`.
- Um timeout em Order significa que não recebeu resposta a tempo. Payment pode ainda estar a processar ou já ter concluído com sucesso. Repetir o mesmo `order_id` e montante, sem criar outra compra para repetir o pagamento.
- Não limpar a associação nem um sucesso devido a uma alteração da configuração de falhas. A [proposta da etapa 2](payment-storage-design.md) define armazenamento e durabilidade com uma réplica e um processo. Não admite múltiplos processos/réplicas sem revisão da coordenação.

## Consulta: GET /payments/orders/{order_id}

Só de leitura: nunca processa, nunca aplica a configuração de falhas, não toma o lock da compra e não altera a base de dados. Serve para o Order saber o que aconteceu a um pagamento depois de um timeout ou de uma falha de ligação, sem repetir a cobrança. Não conta em `payment_requests_total` nem no histograma.

Responde sempre `200` com um corpo `{"order_id", "status", "payment"}`:

| `status` | `payment` | Significado |
|---|---|---|
| `SUCCESS` | Payment original | Existe um sucesso para a compra. É definitivo. |
| `FAILED` | Última tentativa falhada | Há tentativas, todas falhadas, e nenhuma em curso. |
| `PROCESSING` | `null` | Neste processo, um `POST /payments` desta compra está em curso ou à espera do lock. |
| `NOT_FOUND` | `null` | Não há nenhuma tentativa registada. Inclui uma compra associada cuja tentativa nunca foi gravada (por exemplo, reinício a meio). |

```json
{"order_id": "3f2b8a52-9c1e-4d7a-8f0b-2a6c1d9e4b10", "status": "NOT_FOUND", "payment": null}
```

- `order_id` que não seja UUID: `422`. Erro de armazenamento: `500` com `{"detail": "Payment storage unavailable"}`.
- `SUCCESS` tem prioridade sobre `PROCESSING`: se já há sucesso, os pedidos em espera vão devolvê-lo sem nova cobrança.
- O GET descreve o histórico das tentativas. Um resultado `NOT_FOUND` ou `FAILED` não autoriza a libertação de bilhetes.

## Cancelamento interno por encomenda

O Order envia `POST /payments/orders/{order_id}/cancel` sem corpo. A operação é idempotente e nunca inicia uma cobrança. Responde com HTTP 200 e o identificador da encomenda.

| Estado | Campo `payment` | Decisão do Order |
|---|---|---|
| `SUCCESS` | Pagamento já concluído | Validar o identificador e o montante, confirmar a compra e publicar o evento. |
| `CANCELLED` | `null` | Libertar a reserva e terminar a compra em `FAILED`. |

O Payment verifica a existência de sucesso e regista o cancelamento na mesma transação SQLite. A gravação da cobrança verifica esse registo dentro da sua própria transação. Após o cancelamento, mesmo uma cobrança que já estava em processamento recebe HTTP 409 com o código `PAYMENT_CANCELLED`. O bloqueio persiste após reinício. O GET continua a devolver a última tentativa, ou `NOT_FOUND` se nenhuma foi gravada.

Se a resposta ao cancelamento se perder ou for inválida, a Saga conserva a reserva e volta a pedir a decisão. A operação não reembolsa pagamentos concluídos.
- `PROCESSING` e erros de rede não permitem concluir nada: o Order mantém a compra pendente e volta a consultar.

## Interpretação pelo cliente Order

Order só considera pagamento bem-sucedido quando recebe `200` ou `201`, um objeto Payment válido com `status: "SUCCESS"` e `order_id`/`amount` correspondentes ao pedido. Só depois pode confirmar a compra e publicar `OrderCreated`.

| Resultado observado por Order | Tratamento |
|---|---|
| `200`/`201` com sucesso válido e correspondente | Prosseguir para confirmação e publicação. |
| `500`, falha de ligação ou timeout | Não confirmar; elegível para retry sujeito ao CB e à política de tentativas. |
| `409` ou `422` | Não confirmar e não repetir automaticamente; corrigir o conflito/pedido. |
| `2xx` com corpo inválido, `FAILED` ou dados divergentes | Falha de protocolo; não confirmar nem publicar. Não fazer retry automático nesta proposta. |
| Outro código HTTP | Resultado inesperado; não confirmar nem publicar e não fazer retry automático nesta proposta. |

Os parâmetros de timeout, máximo de tentativas, jitter e condições de abertura/recuperação do Circuit Breaker pertencem à etapa de resiliência. Quando o circuito está OPEN, Order não chama Payment nem faz retry.

O `503` com `{"error": "Payment system unavailable, try again later"}` é produzido por Order quando o circuito está aberto. Não é uma resposta deste endpoint de Payment. A resposta pública de Order e a publicação RabbitMQ permanecem responsabilidades da Pessoa 1.

## Cenários de aceitação para a implementação futura

| Cenário | Resultado esperado |
|---|---|
| Pedido válido, sem falha injetada | `201/SUCCESS`, cinco campos válidos e montante correspondente. |
| Mesmo pedido após sucesso | `200`, objeto idêntico ao sucesso original, sem nova cobrança. |
| Repetição após sucesso com falhas/atrasos configurados | `200` original, sem reaplicar degradação artificial. |
| Falha simulada seguida de nova tentativa bem-sucedida | Primeiro `500/FAILED`, depois `201/SUCCESS`, com identificadores distintos. |
| Outro montante após sucesso ou falha | `409`, sem alterar a associação e sem novo processamento. |
| UUID inválido ou campo obrigatório ausente | `422`, sem criar tentativa nem associação. |
| Montante inválido ou campo adicional | `422`, sem criar tentativa nem associação. |
| Pedidos simultâneos iguais com sucesso | Uma única tentativa bem-sucedida; restantes recuperam o mesmo sucesso. |
| Pedidos simultâneos com montantes diferentes | Apenas uma associação; o outro montante recebe `409`. |
| Resposta de sucesso perdida/timeout em Order | Repetição recupera o sucesso original, sem duplicação. |
| Erro técnico ou resposta inválida | Order não confirma a compra nem publica `OrderCreated`. |

O contrato foi criado documentalmente na etapa 1. O subconjunto já implementado e verificado está identificado no início deste documento; os restantes cenários continuam por implementar/testar. O desenho completo está em [persistência e idempotência de Payment](payment-storage-design.md). SQLite, repetições sequenciais/concorrentes e cancelamentos estão implementados nas etapas 5–6; configuração de falhas em memória implementada na etapa 7. A taxa de erros foi aplicada na etapa 8. Atrasos implementados na etapa 9. GET /metrics e o Counter payment_requests_total foram implementados na etapa 10. Histograma payment_processing_duration_seconds implementado na etapa 11, medindo todos os POST /payments até ao início da resposta, incluindo atraso e espera pelo lock. Alinhar o contrato com a Pessoa 1 e a topologia com a Pessoa 3.

Documento preparado com apoio de OpenAI Codex na definição e revisão do contrato HTTP e dos cenários de aceitação.
