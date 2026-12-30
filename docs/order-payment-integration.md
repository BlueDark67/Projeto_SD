# Integração Order–Payment — entrega à Pessoa 1

> **Roteiro histórico de 18/11/2026.** As etapas e tarefas abaixo refletem o planeamento inicial. Para a implementação atual, consulte o [README](../README.md#estado-da-parte-ii) e a [verificação de 30/12/2026](verificacao-parte-ii-2026-12-30.md).

Payment está implementado e validado isoladamente: 99 testes locais aprovados, imagem `ticketmei-payment:local`, execução Docker healthy e persistência após recriar o contentor. Isto não comprova a integração com Order. Na branch local inspecionada, Order ainda devolve 202/PENDING, publica imediatamente OrderCreated e não chama Payment. As referências remotas guardadas localmente também não mostraram a nova implementação; não foi feito fetch nem se conclui daí que a Pessoa 1 não tenha trabalho noutra branch.

Este documento é um roteiro manual para partilhar com o grupo. Não altera Order, cria testes automáticos, publica alterações ou substitui a entrega da Pessoa 1.

## 1. Referências e responsabilidades

- [Contrato HTTP de Payment](payment-api-contract.md): pedidos, respostas e repetições.
- [Persistência e idempotência](payment-storage-design.md): SQLite, concorrência e recuperação.
- [Execução e verificação Docker de Payment](../README.md#execução-isolada-de-payment-em-contentor): build, volume, HEALTHCHECK e configuração.

| Responsável | Entrega nesta integração |
|---|---|
| Pessoa 1 | Cliente HTTP em Order, CB/retries, estados/respostas da compra e publicação após sucesso. |
| Pessoa 2 — utilizador | Disponibilizar Payment, explicar o contrato, configurar cenários, validar resultados e corrigir incompatibilidades do lado Payment. |
| Pessoa 3 | Integração definitiva em Compose/Kubernetes, Services, variáveis, scraping, dashboards e GHCR/CI/CD. |
| Grupo | Rever contrato, parâmetros de resiliência e evidência dos testes. |

A validação completa de consumo pelo Notification pertence à etapa 14. Nesta etapa recolhe-se evidência do produtor Order: confirmação só depois do pagamento e ausência de publicação em falha.

## 2. Dados para configurar o cliente em Order

| Item | Valor/comportamento disponível em Payment |
|---|---|
| Porta interna | 8004 |
| Order no host, Payment com porta local publicada | `http://127.0.0.1:8004` |
| Ambos na mesma rede Docker, Payment com nome/alias payment | `http://payment:8004` |
| Criação/processamento | POST /payments, JSON |
| Administração de falhas | POST /payments/configure-faults |
| Métricas | GET /metrics |
| Persistência em contentor | PAYMENT_DATABASE_PATH=/var/lib/payment/payments.db; montar todo /var/lib/payment |
| Execução | Uma réplica e um worker; UID/GID 10001 |
| Imagem local | ticketmei-payment:local; não publicada em GHCR nesta etapa |

Localhost dentro de um contentor refere-se ao próprio contentor. A variável de endereço do cliente Order deve ser entregue pela Pessoa 1; `PAYMENT_URL` é apenas uma sugestão de nome, não uma variável já implementada em Order.

O cliente envia o UUID da compra criado por Order e o seu total_amount como string positiva com duas casas, sem float ou arredondamento durante o envio:

```json
{
  "order_id": "2eea88a3-0546-4507-bfd8-937410f94975",
  "amount": "40.00"
}
```

| Resposta de Payment | Tratamento necessário em Order |
|---|---|
| 201/SUCCESS | Validar os cinco campos e correspondência de order_id/amount; confirmar a compra e publicar só depois. |
| 200/SUCCESS | Sucesso anterior recuperado: mesmo tratamento de sucesso, sem nova cobrança. |
| 500 com Payment FAILED | Falha simulada persistida, elegível para retry sujeito ao CB. |
| 500 com detail ou corpo técnico | Falha técnica; não assumir ausência de pagamento. |
| Falha de ligação ou timeout | Resultado desconhecido; retry com o mesmo order_id e montante. |
| 409 ou 422 | Não repetir automaticamente; corrigir conflito/pedido. |
| 2xx com corpo inválido/FAILED ou dados divergentes | Não confirmar nem publicar; tratar como falha de protocolo. |

O UUID mantém-se nas tentativas da mesma compra. Voltar a enviar POST /orders inicia uma compra diferente no contrato atual; não é uma forma de testar retry da mesma compra. A Pessoa 1 deve demonstrar a reutilização do UUID nas chamadas internas de retry.

Payment só simula e persiste pagamentos. Não muda o estado de Order, não publica no RabbitMQ e não confirma a compra. Order só responde 201/CONFIRMED e publica OrderCreated após sucesso válido. O 503 com `{"error":"Payment system unavailable, try again later"}` é produzido por Order quando o CB está OPEN.

Perante um 409 `INSUFFICIENT_STOCK`, o Order só espera quando o mesmo processo tem reservas ativas para o evento que possam devolver bilhetes. Quando uma dessas compras termina, repete a reserva com o mesmo `order_id`. O prazo total de espera é de 10 s por omissão (`STOCK_WAIT_SECONDS`). Sem reservas ativas ou esgotado o prazo, devolve 409. Só chama o Payment depois de reservar.

Pagamento concluído em Payment seguido de falha ao persistir Order ou publicar RabbitMQ não deve provocar nova cobrança. Repetir o pagamento com a mesma referência recupera SUCCESS. O tratamento do estado/publicação nesse caso deve ser explicado pela Pessoa 1; o roteiro não presume transação atómica entre SQLite de Order e RabbitMQ.

## 3. Checklist antes de executar o roteiro

Todos os campos abaixo são pré-requisitos externos, ainda pendentes. Preencher com a versão efetivamente entregue, sem inventar parâmetros ou marcar testes como executados.

| Entrega da Pessoa 1 | Estado atual |
|---|---|
| Branch/commit com cliente Payment, CB e retries | Pendente |
| Nome e valor da variável de endereço Payment | Pendente |
| Timeouts de ligação/leitura e orçamento total do cliente | Pendente |
| Máximo de tentativas, definição de tentativa/retry e jitter | Pendente |
| Limiar de abertura: contagem por chamada ou por compra, janela e/ou latência | Pendente |
| Tempo OPEN, sondagens HALF-OPEN e critério de recuperação | Pendente |
| Timeout do Gateway superior ao orçamento esperado de Order | Pendente; Gateway local atual usa 10 s |
| Códigos/payloads após falha de pagamento com tentativas esgotadas | Pendente; só OPEN tem 503/payload fixado no enunciado |
| Respostas/estados e publicação apenas após pagamento bem-sucedido | Pendente de demonstração |
| Logs/identificação de compras que falharam, quando o erro HTTP não inclui order_id | Pendente |
| Métricas CB/cliente e evidência do produtor RabbitMQ | Pendente |

Preparar um ambiente de integração sem outro tráfego, com bases/volume de teste e broker configurado pela Pessoa 1. Os endereços internos têm de ser alcançáveis a partir do processo Order. Os comandos abaixo usam o acesso administrativo local para isolar Order–Payment; a verificação pública pelo Gateway será adicional, respeitando o rate limiter.

Não executar o roteiro contra o Order antigo: receber 202/PENDING indica pré-requisito por cumprir, não falha em Payment. Não integrar branches, arrancar Kubernetes, publicar imagens ou alterar infraestrutura implicitamente para resolver este requisito.

## 4. Preparar a sessão PowerShell

Os comandos seguintes são instruções manuais, não um executor de testes. Usar Windows PowerShell 5.1 ou PowerShell 7, após preencher os pré-requisitos.

```powershell
$PaymentBaseUrl = 'http://127.0.0.1:8004'
$OrderBaseUrl = 'http://127.0.0.1:8002'
$EventId = 1
$ValidationHttpTimeoutSeconds = [int](Read-Host 'Timeout deste roteiro em segundos, superior ao orçamento total de Order e às esperas previstas')
if ($ValidationHttpTimeoutSeconds -le 0) { throw 'Indicar um timeout de validação positivo.' }

function Invoke-TicketMEIJson {
    param(
        [Parameter(Mandatory = $true)][ValidateSet('GET', 'POST')][string]$Method,
        [Parameter(Mandatory = $true)][string]$Uri,
        [hashtable]$Body
    )
    $requestOptions = @{
        Method = $Method
        Uri = $Uri
        UseBasicParsing = $true
        ErrorAction = 'Stop'
        TimeoutSec = $ValidationHttpTimeoutSeconds
    }
    if ($null -ne $Body) {
        $requestOptions.ContentType = 'application/json'
        $requestOptions.Body = $Body | ConvertTo-Json -Depth 10 -Compress
    }
    try {
        $reply = Invoke-WebRequest @requestOptions
        $httpStatus = [int]$reply.StatusCode
        $replyText = [string]$reply.Content
    }
    catch {
        $reply = $_.Exception.Response
        if ($null -eq $reply) { throw } # Timeout/ligação: não inventar código HTTP.
        $httpStatus = [int]$reply.StatusCode
        $replyText = $_.ErrorDetails.Message
        if ([string]::IsNullOrWhiteSpace($replyText)) {
            if ($reply.PSObject.Methods.Name -contains 'GetResponseStream') {
                $reader = [System.IO.StreamReader]::new($reply.GetResponseStream())
                try { $replyText = $reader.ReadToEnd() } finally { $reader.Dispose() }
            }
            elseif ($null -ne $reply.Content) {
                $replyText = $reply.Content.ReadAsStringAsync().GetAwaiter().GetResult()
            }
        }
    }
    $parsedBody = $null
    if (-not [string]::IsNullOrWhiteSpace($replyText)) {
        try { $parsedBody = $replyText | ConvertFrom-Json } catch { $parsedBody = $replyText }
    }
    [pscustomobject]@{ StatusCode = $httpStatus; Body = $parsedBody; RawBody = $replyText }
}

function Set-TicketMEIFaults {
    param([double]$ErrorRate = 0, [double]$DelaySeconds = 0)
    Invoke-TicketMEIJson -Method POST -Uri "$PaymentBaseUrl/payments/configure-faults" -Body @{
        error_rate = $ErrorRate
        delay_seconds = $DelaySeconds
    }
}

function New-TicketMEITestOrder {
    Invoke-TicketMEIJson -Method POST -Uri "$OrderBaseUrl/orders" -Body @{
        event_id = $EventId
        quantity = 4
        email = 'integration@example.com'
    }
}
```

Os valores URL/event_id acima referem-se ao ambiente local proposto; confirmar o evento no dataset usado. O timeout do roteiro é apenas o prazo da ferramenta manual: não configura o timeout do cliente de Order nem do Gateway. Não usar emails reais ou guardar credenciais na evidência.

## 5. Sucesso normal e correspondência entre serviços

Com CB disponível/CLOSED e Payment acessível:

```powershell
$normal = Set-TicketMEIFaults
if ($normal.StatusCode -ne 200) { throw 'Configuração de Payment falhou.' }
$order = New-TicketMEITestOrder
$order
if ($order.StatusCode -ne 201 -or $order.Body.status -ne 'CONFIRMED') {
    throw 'Order ainda não demonstrou 201/CONFIRMED; guardar resposta e verificar a versão.'
}
$OrderId = [string]$order.Body.order_id
$Amount = [string]$order.Body.total_amount
if ([string]::IsNullOrWhiteSpace($OrderId) -or $Amount -notmatch '^(0|[1-9][0-9]*)\.[0-9]{2}$') {
    throw 'Identificador ou formato monetário incompatível na resposta de Order.'
}
$storedOrder = Invoke-TicketMEIJson -Method GET -Uri "$OrderBaseUrl/orders/$OrderId"
if ($storedOrder.StatusCode -ne 200 -or $storedOrder.Body.status -ne 'CONFIRMED') {
    throw 'Confirmar persistência do estado da compra em Order.'
}
$payment = Invoke-TicketMEIJson -Method POST -Uri "$PaymentBaseUrl/payments" -Body @{
    order_id = $OrderId
    amount = $Amount
}
if ($payment.StatusCode -ne 200 -or $payment.Body.status -ne 'SUCCESS' -or
    $payment.Body.order_id -ne $OrderId -or $payment.Body.amount -ne $Amount) {
    throw 'Payment não recuperou o sucesso que Order deveria ter criado; guardar evidência.'
}
$payment
```

A chamada direta é diagnóstica e deve recuperar um sucesso com 200. Se devolver 201, criou agora um pagamento que deveria existir: interromper o cenário e investigar. Executar apenas com dados isolados de integração. Esta chamada incrementa métricas de Payment e deve ser separada das chamadas efetuadas por Order.

Guardar a evidência da Pessoa 1 de que a publicação OrderCreated ocorreu após pagamento e confirmação; o simples estado da fila ou ausência de um log isolado não prova a ordem dos acontecimentos.

## 6. Falha persistente e recuperação

```powershell
Set-TicketMEIFaults -ErrorRate 1 -DelaySeconds 0
$failedOrder = New-TicketMEITestOrder
$failedOrder
if ($failedOrder.StatusCode -lt 400) { throw 'Compra confirmada indevidamente durante falha persistente.' }
```

Verificar com a Pessoa 1 as tentativas, código/payload efetivos e estado FAILED. Se a resposta não incluir UUID, identificá-lo nos logs da implementação entregue antes de consultar:

```powershell
$FailedOrderId = Read-Host 'UUID da compra falhada, identificado na resposta ou nos logs de Order'
$failedState = Invoke-TicketMEIJson -Method GET -Uri "$OrderBaseUrl/orders/$FailedOrderId"
$failedState
if ($failedState.StatusCode -ne 200 -or $failedState.Body.status -ne 'FAILED') {
    throw 'Falta comprovar FAILED em Order.'
}
Set-TicketMEIFaults -ErrorRate 0 -DelaySeconds 0
```

Comprovar ausência de confirmação/publicação através dos testes ou registos do produtor fornecidos pela Pessoa 1. Após recuperar o CB conforme o perfil entregue, iniciar outra compra e repetir o cenário de sucesso. Não exigir que a compra anterior FAILED volte automaticamente a CONFIRMED: o contrato atual de Order não define reabertura dessa compra.

## 7. Timeout e retry sem cobrança duplicada

Usar o timeout de leitura efetivo de Order, obtido na checklist; não presumir que são os dez segundos do Gateway:

```powershell
$PaymentReadTimeoutSeconds = [double](Read-Host 'Timeout de leitura do cliente Payment em Order, confirmado pela Pessoa 1')
if ($PaymentReadTimeoutSeconds -le 0) { throw 'Indicar o timeout efetivo positivo.' }
$InjectedDelaySeconds = $PaymentReadTimeoutSeconds + 2
Set-TicketMEIFaults -ErrorRate 0 -DelaySeconds $InjectedDelaySeconds
try {
    $timedOrder = New-TicketMEITestOrder
    $timedOrder
}
finally {
    Set-TicketMEIFaults -ErrorRate 0 -DelaySeconds 0
}
```

O snapshot de uma tentativa em curso não é alterado pela reposição. Se Order responder antes de Payment concluir, aguardar a conclusão da tentativa original antes de concluir que não houve pagamento. Recolher logs do cliente para demonstrar que os retries mantiveram o mesmo order_id/montante e os logs/estado de Payment para comprovar no máximo um SUCCESS.

Repetir diretamente POST /payments com o UUID/montante conhecido depois de um sucesso deve devolver 200 com o mesmo id/timestamp; essa verificação de Payment, sozinha, não prova que Order implementou corretamente os retries. A Pessoa 1 deve fornecer a evidência das chamadas internas e do comportamento do CB. O estado de uma compra cujo pagamento concluiu depois do orçamento de Order deve ser analisado e documentado, sem confirmação prematura ou promessa de reconciliação automática inexistente.

## 8. Circuito aberto e recuperação

Guardar amostras administrativas antes/depois:

```powershell
$paymentMetricsBaseline = (Invoke-WebRequest -UseBasicParsing -Uri "$PaymentBaseUrl/metrics").Content
$orderMetricsBaseline = (Invoke-WebRequest -UseBasicParsing -Uri "$OrderBaseUrl/metrics").Content
Set-TicketMEIFaults -ErrorRate 1 -DelaySeconds 0
```

Com a Pessoa 1, gerar compras até observar OPEN de acordo com a janela e o limiar entregues. Não deduzir número de chamadas a partir do número de compras: cada compra pode ter retries. Só depois de comprovar OPEN, submeter outra compra dentro do período OPEN:

```powershell
$paymentMetricsBefore = (Invoke-WebRequest -UseBasicParsing -Uri "$PaymentBaseUrl/metrics").Content
$orderMetricsBefore = (Invoke-WebRequest -UseBasicParsing -Uri "$OrderBaseUrl/metrics").Content
$openOrder = New-TicketMEITestOrder
$openOrder
if ($openOrder.StatusCode -ne 503 -or
    $openOrder.Body.error -ne 'Payment system unavailable, try again later' -or
    $null -ne $openOrder.Body.detail) {
    throw 'Resposta OPEN não corresponde ao payload do enunciado.'
}
$paymentMetricsAfter = (Invoke-WebRequest -UseBasicParsing -Uri "$PaymentBaseUrl/metrics").Content
$orderMetricsAfter = (Invoke-WebRequest -UseBasicParsing -Uri "$OrderBaseUrl/metrics").Content
Set-TicketMEIFaults -ErrorRate 0 -DelaySeconds 0
```

Comparar payment_client_requests_total e payment_requests_total antes/depois desse pedido OPEN, não desde o início da degradação: não pode haver nova chamada. Evitar sondagens de outros clientes, tráfego concorrente e consultas diagnósticas diretas POST /payments nesse intervalo. GET /metrics e configure-faults não contam como pagamentos.

Verificar circuit_breaker_state (0=CLOSED, 1=OPEN, 2=HALF-OPEN) e circuit_breaker_fallbacks_total. Depois da reposição, aguardar o período OPEN efetivo e gerar as sondagens/novas compras necessárias para a transição HALF-OPEN → CLOSED. HALF-OPEN pode ser breve: uma única amostra de scraping pode não o captar; usar também logs ou evidência de testes da Pessoa 1. Confirmar uma compra final 201/CONFIRMED. Não forçar reset do CB sem registar essa ação, pois não demonstraria recuperação automática.

## 9. Evidência e encerramento

Guardar, sem credenciais ou dados pessoais reais:

- Branch/commit e configuração efetiva de cada serviço.
- Pedidos/respostas, UUIDs e montantes correlacionados; diagnóstico direto identificado separadamente.
- Estados persistidos de Order e resultado de Payment, distinguindo falha simulada, erro técnico e timeout.
- Amostras de métricas e logs de retries/CB, incluindo ausência de chamadas quando OPEN.
- Evidência do produtor de que não publica confirmação em falha e só publica após sucesso.

No fim, repor sempre Payment, também se um cenário for interrompido:

```powershell
Set-TicketMEIFaults -ErrorRate 0 -DelaySeconds 0
```

Não remover bases, volumes ou recursos existentes para limpar a evidência. A gestão de recursos temporários deve identificar apenas os criados para esta validação.

**Critério de progresso:** documento e roteiro disponíveis concluem apenas a preparação 13.1. A etapa 13 só fica concluída quando a versão de Order estiver disponível e os cenários conjuntos tiverem resultados registados. Até lá, guardar o estado como pendente da entrega externa, sem inventar testes aprovados. A preparação da etapa 14 está em [Notification após confirmação do pagamento](payment-notification-validation.md), com testes locais e roteiro; a validação conjunta continua pendente. Depois segue-se a integração definitiva com a infraestrutura da Pessoa 3.

OpenAI Codex apoiou a preparação deste documento, dos comandos PowerShell e dos cenários de validação. Não contactou a Pessoa 1 nem executou a integração neste trabalho documental.

A entrega de infraestrutura e o roteiro dos dois ambientes estão em [Payment em Compose, Kubernetes e Prometheus — etapa 15.1](payment-infrastructure-validation.md). A validação integrada depende da nova versão de Order e das configurações da Pessoa 3.
