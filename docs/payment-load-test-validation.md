# Teste de carga e documentação — etapa 16.1

Estado em 18/11/2026: **roteiro preparado; ensaio não executado e etapa 16 pendente**. O utilizador mantém a Pessoa 2: Catalog, Notification e Payment. Este documento prepara a participação no teste da Pessoa 3; não implementa um script k6 nem comprova resultados de carga.

## Referências e responsabilidades

- [Contrato HTTP de Payment](payment-api-contract.md) e [persistência/idempotência](payment-storage-design.md).
- [Order–Payment, etapa 13.1](order-payment-integration.md): helpers PowerShell, perfil CB e cenários funcionais.
- [Notification, etapa 14.1](payment-notification-validation.md): evidência causal de publicação/consumo.
- [Compose, Kubernetes e métricas, etapa 15.1](payment-infrastructure-validation.md): entrega de infraestrutura e consultas Prometheus.
- [Execução e testes de Payment](../README.md#payment).

| Pessoa | Antes do ensaio | Durante e após o ensaio |
|---|---|---|
| 1 | Entregar Order integrado, commit, contratos de resposta e perfil efetivo de timeout/retry/jitter/CB | Identificar transições, chamadas/retries em curso e evidência de confirmação/publicação. |
| 2 — utilizador | Confirmar Payment, configuração de falhas, persistência e testes Notification | Aplicar/repor falhas, acompanhar métricas e correlacionar pagamentos/notificações com o produtor. |
| 3 | Entregar cenário k6, infraestrutura, scraping e dashboards; resolver rate limiter | Executar carga, recolher séries/resultados, registar capacidade do gerador e publicar evidências com o grupo. |

## Pré-requisitos e ficha de execução

Preencher antes de iniciar cada execução. Campos não preenchidos impedem concluir o ensaio, mas não impedem preparar este roteiro.

| Campo | Valor nesta preparação |
|---|---|
| Ambiente e contexto/namespace, quando aplicável | Por preencher com a Pessoa 3. |
| Data/hora/fuso e identificador da execução | Por preencher; guardar instantes em ISO 8601 com offset. |
| Commits, revisão de infraestrutura, imagens e digest/tags efetivos | Por preencher. |
| Script k6, versão, comando exato e destino do resultado | A entregar pela Pessoa 3; não existe ainda um comando validado para o novo cenário. |
| URL do Gateway e acesso administrativo interno a Payment | Por preencher conforme etapa 15.1. |
| Rate limiter efetivo e configuração aplicada para o ensaio | Por preencher; deve permitir 50 compras/s pelo caminho normal. |
| Timeout por tentativa, orçamento total, retries/jitter e parâmetros CB | A entregar pela Pessoa 1, incluindo período OPEN e sondagens HALF-OPEN. |
| Referência normal e observação após reposição | Durações em segundos a acordar com Pessoas 1/3 antes de executar, suficientes para observar o perfil CB e recolhas. |
| VUs pré-alocados/máximos e timeout do gerador | A definir pela Pessoa 3 a partir do orçamento total de Order e capacidade disponível. |
| Perfil de falha escolhido | Erros OU atraso, conforme tabela abaixo. |
| Event IDs válidos, quantidades e identificadores de correlação | Por preencher; payloads válidos segundo Order, sem erros 4xx propositados neste cenário. |
| Destinos de logs, métricas, resultados e capturas | Por preencher, sem credenciais ou dados pessoais reais. |

- [ ] Etapas 13–15 validadas no ambiente escolhido: Payment chamado pelo novo Order, confirmação/notificação corretas e scraping real ativo.
- [ ] Gateway acessível ao gerador, sem contornar o rate limiter enviando a carga diretamente a Order ou Payment.
- [ ] Uma réplica/worker Payment, volume persistente e imagem efetiva confirmados; não reiniciar ou escalar durante a medição.
- [ ] Gerador e serviços com recursos disponíveis; não ligar Kubernetes implicitamente. O utilizador desligou-o após pressão de memória.
- [ ] Perfis CB e contratos de falha esgotada confirmados; não inventar códigos que a Pessoa 1 ainda não entregou.
- [ ] Acesso administrativo testado, baseline de métricas guardada e relógios dos participantes alinhados; anotar desvios conhecidos.

O [script k6 atual](../k6/load-test.js) corresponde à Parte I: 50 VUs no cenário de eventos, compras 202/PENDING e rajada direta a Order. Não comprova 50 POST /orders por segundo. O seu ERROR_RATIO injeta pedidos 4xx; não configura a probabilidade de falha de Payment.

## Perfil do novo cenário — entrega da Pessoa 3

Usar chegadas constantes de **50 iterações por segundo**, cada uma com um POST /orders pelo Gateway, payload válido e identificação da execução. Distinguir iterações iniciadas, pedidos efetivamente enviados, respostas e chamadas internas a Payment. Evitar polling ou outros pedidos no mesmo cenário que tornem ambígua a taxa de compras.

Dimensionar VUs para a duração completa do pedido Order, incluindo retries e timeouts; 50 VUs não garantem 50 pedidos/s. Registar dropped_iterations, utilização do gerador e tráfego efetivo. Se a capacidade ou o rate limiter impedirem a carga, registar limitação/reprovação e repetir após correção; não apresentar a taxa configurada como taxa comprovada.

Não copiar os thresholds globais do teste antigo: a degradação pretende produzir falhas. O novo cenário deve guardar códigos/corpos e latências por fase, distinguindo 201/CONFIRMED, fallback 503 com payload contratual, falhas esgotadas acordadas, timeout do cliente e respostas inesperadas. Não mascarar todos os 5xx como sucesso. Registar 429 separadamente: não demonstra CB OPEN. Usar tags de baixa cardinalidade para fase/perfil; UUIDs ficam nos dados de evidência/logs, não nos labels Prometheus.

| Perfil independente | error_rate | delay_seconds | Duração da configuração degradada |
|---|---|---|---|
| Erros | 0.8 | 0 | 120 segundos |
| Atraso | 0 | 10 | 120 segundos |

Executar um perfil por ensaio. Caso sejam realizados ambos, usar execuções separadas, novas compras, Payment reposto e CB novamente CLOSED antes da referência seguinte. A fração de erros observada não tem de ser exatamente 80%: há aleatoriedade, retries e períodos sem novas chamadas durante OPEN.

## Sequência operacional conjunta

Os comandos abaixo são instruções futuras, não foram executados nesta preparação. Carregar as funções do roteiro 13.1 e ajustar PaymentBaseUrl e o timeout administrativo ao ambiente e às esperas previstas. A carga usa o Gateway; PaymentBaseUrl é exclusivamente administrativo.

1. Preencher a ficha e validar contratos/saúde/targets. Repor Payment a zero; confirmar resposta HTTP 200 e os dois campos devolvidos. Aguardar a recuperação normal do CB e confirmar uma compra válida antes da referência.
2. Pessoa 3 inicia a carga de 50 pedidos/s e regista o início. Manter a referência durante a janela previamente registada, sem alterações de configuração nem tráfego de diagnóstico não identificado.
3. Pessoa 2 aplica um dos perfis abaixo e guarda pedido, resposta e instantes de envio/receção. Definir o início operacional da janela degradada pela confirmação 200; manter a configuração durante 120 s. Se o pedido falhar ou o instante da aplicação ficar incerto, não considerar a janela válida.
4. Pessoa 1 acompanha CLOSED → OPEN; Pessoa 3 recolhe latências/chamadas; Pessoa 2 acompanha Payment e Notification. Pedidos em curso podem manter o snapshot anterior à alteração; preservar essa distinção.
5. No fim da janela, repor os dois campos a zero, guardar a resposta e manter a carga durante a janela de recuperação acordada. Não reiniciar processos nem forçar reset do CB para demonstrar recuperação automática.
6. Confirmar HALF-OPEN → CLOSED e novas compras bem-sucedidas. Pessoa 3 termina o gerador conforme o procedimento entregue, aguardando/recolhendo os resultados de pedidos em curso. Repor e verificar Payment novamente no encerramento.

Reposição inicial/final, também em caso de interrupção:

```powershell
$reply = Set-TicketMEIFaults -ErrorRate 0 -DelaySeconds 0
if ($reply.StatusCode -ne 200 -or $reply.Body.error_rate -ne 0 -or $reply.Body.delay_seconds -ne 0) {
    throw 'Reposição de Payment não confirmada; registar e resolver antes de encerrar.'
}
Get-Date -Format o
$reply
```

Escolher **apenas um** dos blocos seguintes. Não executar os dois em sequência na mesma janela.

```powershell
Get-Date -Format o
$reply = Set-TicketMEIFaults -ErrorRate 0.8 -DelaySeconds 0
if ($reply.StatusCode -ne 200 -or $reply.Body.error_rate -ne 0.8 -or $reply.Body.delay_seconds -ne 0) {
    throw 'Perfil de erros não confirmado; ensaio inválido.'
}
Get-Date -Format o
$reply
```

```powershell
Get-Date -Format o
$reply = Set-TicketMEIFaults -ErrorRate 0 -DelaySeconds 10
if ($reply.StatusCode -ne 200 -or $reply.Body.error_rate -ne 0 -or $reply.Body.delay_seconds -ne 10) {
    throw 'Perfil de atraso não confirmado; ensaio inválido.'
}
Get-Date -Format o
$reply
```

A Pessoa 3 coordena o temporizador de 120 s e os limites das fases com a Pessoa 2. Guardar também o intervalo entre envio e confirmação das alterações; não alegar precisão superior à evidência. Reposição afeta novas tentativas, não remove atraso de snapshots já captados. Se a recuperação não ocorrer na janela acordada, registar resultado inconclusivo/reprovado e investigar; não inventar sucesso.

## Evidências e interpretação

Usar as consultas Prometheus da etapa 15.1 e confirmar os nomes/labels reais de Order fornecidos pela Pessoa 1. Recolher contagens e séries antes/durante/depois: payment_requests_total, payment_processing_duration_seconds, payment_client_requests_total, circuit_breaker_state, circuit_breaker_fallbacks_total e orders_initiated_total. Guardar as métricas/logs Notification e RabbitMQ conforme etapa 14.1.

| Verificação | Evidência/critério | Resultado nesta preparação |
|---|---|---|
| Carga | 50 POST /orders/s efetivamente enviados; iterações descartadas e intervalos sem capacidade explicitados. | Não executado. |
| Referência | Compras 201/CONFIRMED, CB CLOSED, métricas e latência de referência registadas. | Não executado. |
| Janela degradada | Configuração escolhida confirmada e mantida 120 s; instantes registados. | Não executado. |
| Abertura | Tempo entre confirmação da falha e primeira transição OPEN, compatível com o perfil real. | Não executado. |
| Fail-fast | Comparar latência/distribuição de respostas OPEN com tentativas degradadas antes da abertura; registar valores, sem threshold arbitrário. | Não executado. |
| Chamadas em OPEN | Nenhuma nova chamada/retry iniciado por Order enquanto OPEN; distinguir conclusão de chamadas em curso e sondagens posteriores HALF-OPEN. | Não executado. |
| Recuperação | Reposição confirmada e transições autónomas HALF-OPEN → CLOSED com novas compras confirmadas. | Não executado. |
| Pagamentos | Amostra correlacionada por order_id, mesmo UUID/montante nos retries; não interpretar retries como cobranças distintas. | Não executado. |
| Notification | Amostra de sucessos com evidência causal do produtor/consumidor; falhas sem confirmação/publicação demonstradas no produtor. | Não executado. |
| Encerramento | Payment a zero, gerador terminado, resultados guardados e limitações documentadas. | Não executado. |

Usar estados não executado, bloqueado por pré-requisito, aprovado ou reprovado; acrescentar evidência e observações por linha. Não atribuir aprovação global se a carga, a janela de falha ou a integração não tiverem sido comprovadas.

O contador Payment é atualizado no início da resposta: pode subir durante OPEN por trabalho iniciado anteriormente. O estado HALF-OPEN pode ser mais breve que o intervalo de scraping; a sua ausência num gráfico exige consultar logs/testes do cliente, não concluir que a transição não existiu. Correlacionar também chamadas iniciadas do cliente para provar ausência de novos pedidos OPEN.

Percentis do histograma Payment incluem repetição, validação e espera por locks; não representam a latência de checkout no Gateway. Comparar métricas de cada camada e os resultados k6 por fase. Não subtrair contadores através de reinícios sem tratar resets. Configuração e scraping não contam como pagamentos; diagnósticos POST /payments contam e devem ser identificados ou feitos fora das janelas medidas.

Notification simula cerca de 100 ms por envio e pode acumular fila sob carga. Registar profundidade, ritmo de consumo e eventual fila pendente; não exigir envio imediato de todas as notificações. Fila vazia e totais agregados não provam causalidade ou exatamente um envio. A análise de unicidade usa os pagamentos persistidos e evidência correlacionada conforme etapas 13/14, sem novas promessas de deduplicação Notification.

## Documentação e fecho

Após o ensaio, preencher a ficha e tabela, ligar resultados k6, consultas/capturas e logs correlacionados sem segredos. Distinguir observação, interpretação e limitação; indicar se a cobertura foi por amostragem. Resultados de Compose e Kubernetes devem identificar o ambiente, sem extrapolar de um para o outro.

**16.1 preparada:** roteiro e READMEs atualizados e revistos. **16 concluída:** participação no ensaio conjunto, evidências avaliadas, testes relevantes aprovados e documentação com instruções/resultados reproduzíveis. As etapas 13–16 continuam pendentes nesta preparação. Não criar commits, publicar imagens ou contactar colegas implicitamente.

OpenAI Codex apoiou o roteiro e a atualização documental. Não implementou o novo cenário k6 nem executou carga nesta etapa.
