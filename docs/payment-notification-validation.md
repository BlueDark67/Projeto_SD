# Notification após confirmação do pagamento — etapa 14.1

> **Roteiro histórico de 18/11/2026.** As etapas e tarefas abaixo refletem o planeamento inicial. Para a implementação atual, consulte o [README](../README.md#estado-da-parte-ii) e a [verificação de 30/12/2026](verificacao-parte-ii-2026-12-30.md).

Os 15 testes locais de Notification passaram sem contactar RabbitMQ, Order, Payment ou outro serviço. Estes testes verificam o consumidor isolado; não demonstram a sequência completa de checkout. A etapa 13 também continua dependente da versão de Order entregue pela Pessoa 1.

## Referências e responsabilidades

- [Contrato de Payment](payment-api-contract.md).
- [Entrega e roteiro Order–Payment, etapa 13.1](order-payment-integration.md).
- [Execução e métricas de Payment](../README.md#métricas-de-payment).
- [Consumidor Notification](../notification/consumers/order_created_consumer.py).

| Pessoa | Responsabilidade |
|---|---|
| 1 | Confirmar e persistir a compra só depois de pagamento válido; publicar OrderCreated nesse momento; fornecer evidência do produtor e do CB/retry. |
| 2 — utilizador | Validar o contrato do evento, consumo, envio simulado, ACK/rejeição, logs e métricas de Notification. |
| 3 | Topologia RabbitMQ e integração definitiva de infraestrutura, scraping e dashboards. |

Notification não consulta Order ou Payment para autorizar o envio. Um OrderCreated válido é tratado como autorização do produtor. Se Order publicar prematuramente, o consumidor atual poderá enviar a notificação: impedir esse evento é responsabilidade do produtor, não algo provado apenas pelos testes locais de Notification.

## Contrato e topologia a alinhar

Payload já aceite, sem campos obrigatórios novos:

```json
{
  "type": "OrderCreated",
  "order_id": "2eea88a3-0546-4507-bfd8-937410f94975",
  "email": "integration@example.com"
}
```

type deve ser OrderCreated; order_id e email mantêm as regras atuais de strings não vazias. Usar UUIDs reais nos cenários integrados, sem acrescentar agora validação UUID/EmailStr ao modelo.

| Item | Implementação local observada | Necessário para a validação conjunta |
|---|---|---|
| Produtor Order | default_exchange, routing key igual à fila | Acordar a migração para orders.exchange prevista no enunciado. |
| Consumidor Notification | Declara e consome RABBITMQ_QUEUE, por omissão order_created | Alinhar fila, exchange, tipo, routing key e binding com Pessoas 1 e 3. |
| Fila | Durável, prefetch_count=1 | Confirmar que produtor e consumidor usam o mesmo broker/vhost e fila efetiva. |
| Mensagens | Produtor local usa mensagens persistentes e publisher confirms | Preservar estas garantias na nova versão entregue. |
| Tratamento | ACK após sucesso; reject(requeue=False) em mensagem inválida ou falha de envio | Preservar nesta entrega. |

Nenhum encaminhamento foi alterado na etapa 14.1. Alterar apenas o consumidor antes de alinhar o produtor pode interromper o fluxo. Tipo do exchange, routing key, binding e autoria da declaração devem ser registados a partir do acordo do grupo, não presumidos neste documento.

## Executar os testes locais

A partir da raiz, em PowerShell:

```powershell
cd notification
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Se o ambiente já existir, reutilizá-lo. unittest pertence à biblioteca padrão; não há nova dependência de teste. Não é necessário definir RABBITMQ_URL para esta suite: a criação de ligações é mockada e o caso sem URL também é testado.

Executar um ficheiro de testes de cada vez:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p 'test_order_created.py' -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p 'test_order_created_consumer.py' -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p 'test_notification.py' -v
```

Os ficheiros mantêm unittest.main() para execução individual quando os packages locais estão no PYTHONPATH. Os comandos de descoberta acima resolvem os imports a partir de notification/. Executar suites de Payment e Notification em processos separados: ambos os serviços têm packages locais chamados model, services e monitoring.

### Cobertura dos 15 testes

- Modelo: evento válido e round-trip de campos, JSON inválido, campos em falta/vazios/nulos, outro tipo de evento e compatibilidade com as regras antigas de strings não vazias.
- Consumidor: argumentos corretos, ACK após sucesso, ausência de ACK/rejeição durante envio pendente, rejeição sem requeue em payload inválido ou falha de envio.
- Arranque: fila configurada durável, prefetch=1, subscrição do callback, URL ausente sem tentativa de ligação e fecho da ligação se channel/QoS/declaração/consumo falharem.
- Serviço: retorno e log SENT com o UUID correto; falha propagada e log FAILED; diferenças exatas nos Counters e no Histogram em sucesso/falha.

Os testes usam IsolatedAsyncioTestCase, AsyncMock e eventos. A referência local à espera é substituída nos testes, sem mudar globalmente asyncio.sleep ou o comportamento de produção de 100 ms. Os testes de métricas comparam diferenças relativamente ao estado anterior, sem limpar o registry global nem depender da ordem de execução. Não foi alterado código de produção, configuração, política de rejeição ou deduplicação.

## Checklist para a execução conjunta

- [ ] Receber branch/commit do novo Order e completar os cenários essenciais da etapa 13.
- [ ] Registar versões e parâmetros efetivos de retry/timeout/CB, sem inventar valores.
- [ ] Acordar e comprovar exchange, tipo, routing key, binding, fila e vhost efetivos.
- [ ] Garantir ambiente isolado, sem outro produtor ou consumidor a confundir os resultados.
- [ ] Definir como capturar o evento e a evidência de publicação no produtor sem competir com a fila de Notification.
- [ ] Conseguir correlacionar UUID, resultado Payment, estado Order, evento e log SENT/FAILED.
- [ ] Definir a janela dos cenários negativos cobrindo o orçamento real de checkout/retries, eventuais pedidos Payment em curso e o tempo de entrega/processamento no broker.

Uma fila de observação, se usada, deve ter binding próprio conforme a topologia acordada, sem consumir as mensagens da fila de Notification. Não mudar bindings da fila real para instrumentar um teste. Logs do produtor/testes que comprovem a ausência de publicação devem complementar a observação do consumidor.

## Cenários conjuntos

| Cenário | Execução | Evidência necessária |
|---|---|---|
| Sucesso | Repor Payment a zero; criar uma compra pela versão integrada de Order. | Payment SUCCESS, Order CONFIRMED persistido, publicação posterior, evento com mesmo UUID/email, log SENT e ACK após processamento. |
| Payment atrasado | Configurar atraso positivo compatível com o cenário entregue; iniciar uma compra e observar antes da conclusão. | Nenhum evento/notificação antecipado; se o pagamento terminar com sucesso dentro da política de Order, só então confirmar e publicar. Se esgotar o orçamento, analisar como timeout, sem exigir sucesso automático. |
| Falha sem recuperação | Taxa 1, atraso zero, executar até ao resultado final conforme política da Pessoa 1. | Order FAILED, evidência de não publicação e nenhuma notificação correlacionada com esse UUID durante a janela definida. |
| Circuito OPEN | Comprovar OPEN antes de criar outra compra. | Resposta 503 definida no enunciado, nenhuma chamada Payment, nenhuma publicação nem notificação da compra. |
| Retry após falha com sucesso final | Preparar sequência controlada com a Pessoa 1; repor Payment antes de esgotar o orçamento/recuperar CB conforme o perfil. | Mesmo order_id/montante nos retries internos, histórico Payment preservado, confirmação/publicação apenas depois do sucesso final, SENT correspondente. Não usar novo POST /orders como se fosse retry da mesma compra. |
| Payload inválido | Teste local já automatizado; eventual teste em broker só numa fila/ambiente isolado acordado. | Serviço de envio não chamado, reject(requeue=False), sem ACK. |
| Falha no serviço de envio | Teste local com falha simulada na dependência de espera. | FAILED incrementado, duração observada, erro propagado para consumidor, reject sem requeue e sem ACK. Não há endpoint runtime de injeção de falhas em Notification. |

Para cenários com Payment em curso, a reposição de configuração não altera o snapshot da tentativa já iniciada. Repor sempre error_rate/delay_seconds a zero no fim, mesmo se o teste for interrompido; o roteiro da etapa 13.1 fornece os comandos.

Não inferir a ordem apenas dos timestamps de relógios de serviços diferentes. Usar a evidência causal do produtor — pagamento aceite, confirmação persistida, chamada ao publisher — e a correlação por UUID. Se os dados forem insuficientes, registar o cenário como não comprovado.

## Logs, métricas e evidência

Exemplo de consulta administrativa PowerShell, usando as portas locais do ambiente acordado:

```powershell
$NotificationBaseUrl = 'http://127.0.0.1:8003'
$NotificationMetricsBefore = (Invoke-WebRequest -UseBasicParsing -Uri "$NotificationBaseUrl/metrics").Content
# Executar um cenário e recolher o evento/log correlacionado antes da amostra seguinte.
$NotificationMetricsAfter = (Invoke-WebRequest -UseBasicParsing -Uri "$NotificationBaseUrl/metrics").Content
```

Comparar notifications_processed_total{status="SENT"}, notifications_processed_total{status="FAILED"} e notification_processing_duration_seconds_count/_sum. As séries de um estado ainda não observado podem não existir: para calcular diferenças, tratar a ausência inicial como zero.

Os Counters não têm label order_id. O UUID é correlacionado no payload e no log `Notification sent: order_id=... status=SENT` ou no log FAILED. Métricas globais só suportam conclusões sobre uma compra quando o ambiente está isolado. Ausência de incremento, ausência de um log ou fila vazia, isoladamente, não prova que o produtor não publicou.

Guardar versões/configuração efetiva, UUIDs de teste, respostas Order/Payment, estado persistido, payload capturado, logs e amostras antes/depois. Usar emails de teste, como integration@example.com, e não guardar credenciais ou dados pessoais reais.

Notification não implementa deduplicação. Não prometer envio exatamente uma vez: uma republicação ou redelivery pode originar novo envio. Registar separadamente eventos publicados, redeliveries e processamentos observados, sem confundir idempotência de Payment com deduplicação de notificações. Não acrescentar deduplicação ou dead-letter nesta entrega.

## Critérios de progresso

**Etapa 14.1 preparada:** 15 testes locais aprovados e este roteiro disponível. Nenhuma ligação externa foi aberta pela suite; o ambiente notification/.venv está ignorado pelo Git. Não houve alteração de Order, Payment, broker ou infraestrutura.

**Etapa 14 pendente:** só concluir depois de validar, com o novo Order e a topologia acordada, sucesso e ausência de publicação/notificação nos percursos de falha/OPEN, registando evidência suficiente. Os testes locais do consumidor não substituem essa demonstração.

OpenAI Codex apoiou a conversão dos testes e a preparação deste roteiro. Não contactou o grupo nem executou a integração completa nesta etapa.

Para os pré-requisitos e a validação nos dois ambientes, consultar [Compose, Kubernetes e métricas — etapa 15.1](payment-infrastructure-validation.md). Preparar a checklist não comprova o fluxo integrado de Notification.
