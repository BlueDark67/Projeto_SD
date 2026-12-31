# Payment em Compose, Kubernetes e Prometheus — etapa 15.1

> **Roteiro histórico de 18/11/2026.** As etapas e tarefas abaixo refletem o planeamento inicial. Para a implementação atual, consulte o [README](../README.md#estado-da-parte-ii) e a [verificação de 30/12/2026](verificacao-parte-ii-2026-12-30.md).

A imagem local foi validada isoladamente na etapa 12. Isso não comprova execução em Compose, Kubernetes, GHCR, ArgoCD ou scraping real. Nesta etapa documental não foram alteradas configurações de infraestrutura, arrancados serviços, ligado Kubernetes ou publicados artefactos.

## Referências e responsabilidades

- [Payment: execução, contentor e métricas](../README.md#execução-isolada-de-payment-em-contentor).
- [Contrato HTTP](payment-api-contract.md) e [persistência](payment-storage-design.md).
- [Integração Order–Payment, etapa 13.1](order-payment-integration.md).
- [Notification após pagamento, etapa 14.1](payment-notification-validation.md).

| Pessoa | Entrega para a validação |
|---|---|
| 1 | Branch/commit do novo Order, variável real do endereço Payment, timeouts, retries/jitter e perfil CB; confirmação/publicação após pagamento. |
| 2 — utilizador | Contratos e imagem de Payment, apoio aos cenários HTTP, persistência, falhas, métricas e consumo Notification. |
| 3 | Compose, manifests/PVC, publicação GHCR, pipeline, GitOps, scraping e dashboards; execução conjunta e evidências. |

## Inventário observado e alterações a entregar

Estado do checkout local, sem concluir nada sobre branches externas ou runtime:

| Fonte | Observado | Entrega da Pessoa 3 |
|---|---|---|
| [Compose](../docker-compose.yml) | Payment e volume ausentes; rede ticketmei-net existente | Serviço payment, volume persistente, endereço interno para Order e saúde/dependências adequadas. |
| [Prometheus Compose](../prometheus.yml) | Sem alvo Payment; intervalo de recolha 5 s | Job payment com alvo payment:8004 e caminho /metrics. |
| [Manifests](../k8s/) | Sem diretório Payment | Deployment, Service e PVC, segundo os requisitos abaixo. |
| [Prometheus Kubernetes](../k8s/prometheus/scrape-configs.yaml) | Descoberta de Pods por anotações; job recebe label app | Anotar o Pod Payment; evitar acrescentar um segundo alvo estático para o mesmo processo. |
| [CI/CD](../.github/workflows/ci.yml) | Filtros/matrizes e atualização de manifests incluem apenas os quatro serviços antigos | Incluir Payment nos filtros, matrizes automática/manual, imagem GHCR, mapeamento de manifest e git add da atualização automática. |
| [ArgoCD](../argocd/application.yaml) | main, caminho k8s recursivo, sincronização automática | Entregar manifests na revisão acompanhada e comprovar revisão sincronizada/saúde. |
| [k6](../k6/load-test.js) | Espera 202/PENDING | Alinhar smoke tests com o novo contrato de Order antes de depender deste job para publicar imagens. |

O job Compose/k6 é pré-requisito da publicação de imagens. Payment pronto não basta se esse job continuar a testar o contrato antigo. O ensaio de 50 pedidos/s pertence à etapa 16; esta checklist usa apenas tráfego funcional reduzido. O rate limiter do Gateway também precisa de perfil acordado para não confundir 429 com CB OPEN.

## Pré-requisitos a preencher

- [ ] Branch/commit das Pessoas 1 e 3, revisão de cada configuração e imagens/tag/digest efetivos registados.
- [ ] Novo Order disponível; nome real da variável do cliente Payment e perfil de timeout/retry/CB entregues, sem inventar valores.
- [ ] RabbitMQ/exchange/fila/binding alinhados conforme a etapa 14 para testes de Notification.
- [ ] Docker disponível e recursos suficientes; contexto/cluster Kubernetes indicado pela Pessoa 3.
- [ ] StorageClass, PVC, política de retenção, recursos CPU/memória e permissões acordados para o cluster efetivo.
- [ ] Secrets disponibilizados pelo responsável, registando só nomes/referências e nunca credenciais.
- [ ] Acesso administrativo temporário e endereços de Order/Gateway/Prometheus registados para cada ambiente.

Kubernetes foi desligado pelo utilizador após pressão de memória. Não o ligar como efeito implícito de uma verificação Docker. Antes de arrancar Compose, verificar os contentores existentes: os container_name fixos atuais podem colidir mesmo com outro nome de projeto Compose.

## Requisitos técnicos de Payment

| Item | Valor/requisito |
|---|---|
| Build | Contexto payment/ e Dockerfile existente; dependências de produção. |
| Processo | Um worker Uvicorn e uma réplica; sem escalar horizontalmente nesta solução SQLite/locks em memória. |
| Rede | Porta HTTP 8004; Order usa http://payment:8004 na mesma rede/namespace. Entre namespaces, usar o DNS completo acordado. |
| Dados | PAYMENT_DATABASE_PATH=/var/lib/payment/payments.db; montar todo /var/lib/payment para incluir WAL/SHM. |
| Identidade | UID/GID 10001; verificar escrita real no volume. A propriedade do diretório na imagem não garante permissões num PVC montado. |
| Saúde | GET /metrics; Dockerfile já inclui HEALTHCHECK. Kubernetes precisa de probes próprias, pois não executa o HEALTHCHECK Docker. |
| Estado após reinício | Pagamentos persistem; error_rate/delay_seconds e métricas recomeçam a zero. |
| Exposição | Serviço interno; sem porta pública de Payment, Ingress, NodePort ou rota no Gateway. Acesso administrativo temporário limitado a loopback ou exec. |

### Checklist da configuração Compose — Pessoa 3

- [ ] Serviço payment construído a partir de ./payment e ligado à mesma rede que Order/Prometheus.
- [ ] Volume nomeado exclusivo em /var/lib/payment; escrita como UID/GID 10001 comprovada.
- [ ] Endereço interno aplicado à variável real do novo Order; health/dependências coerentes com esse cliente.
- [ ] Job payment no Prometheus, sem duplicação de alvo.
- [ ] Sem publicação habitual da porta 8004; eventual override administrativo usa apenas 127.0.0.1 e é identificado no registo.

### Checklist da configuração Kubernetes/GitOps — Pessoa 3

- [ ] Deployment payment no namespace ticketmei, replicas: 1 e estratégia Recreate para evitar sobreposição de escritores durante atualização.
- [ ] Label app: payment no Pod; porta nomeada http em 8004; Service payment ClusterIP com selector correspondente.
- [ ] PVC montado em /var/lib/payment; estratégia de permissões compatível com o provisionador (incluindo fsGroup quando suportado), verificada por gravação real.
- [ ] Recursos e probes startup/readiness/liveness definidos; probes /metrics não são prova suficiente de escrita na base de dados.
- [ ] Anotações no template do Pod: prometheus.io/scrape="true", prometheus.io/port="8004", prometheus.io/path="/metrics".
- [ ] Imagem publicada ghcr.io/<owner>/ticketmei-payment:sha-<commit> ou digest efetivo; não assumir que a imagem Docker local está disponível no cluster.
- [ ] Pipeline inclui Payment também no mapeamento e staging do manifest; ArgoCD sincroniza a revisão entregue em main.
- [ ] Sem exposição pública direta de Payment e sem segundo alvo Prometheus para o mesmo processo.

## Inspeção dos ambientes

Comandos de leitura para executar **depois** da entrega da Pessoa 3; não foram executados nesta preparação. A partir da raiz, em PowerShell, com as variáveis de ambiente necessárias já fornecidas sem as imprimir:

```powershell
docker compose config --quiet
if ($LASTEXITCODE -ne 0) { throw 'Configuração Compose inválida ou variáveis em falta.' }
docker compose ps
docker compose logs --tail 80 payment
```

config --quiet valida sem imprimir a configuração resolvida, que pode conter credenciais. Tratar logs como evidência a rever antes de partilhar. Para confirmar acesso HTTP a partir do contentor Order, caso mantenha Python disponível:

```powershell
@'
from urllib.request import urlopen
with urlopen("http://payment:8004/metrics", timeout=5) as response:
    print(response.status)
'@ | docker compose exec -T order python -
```

A Pessoa 3 deve confirmar os nomes reais dos recursos. O bloco Kubernetes recusa um contexto por preencher; os nomes payment/Order abaixo são a convenção proposta:

```powershell
$KubeContext = '<contexto-confirmado-pela-Pessoa-3>'
if ($KubeContext.StartsWith('<')) { throw 'Preencher o contexto do cluster antes de continuar.' }
kubectl --context $KubeContext -n ticketmei get deployment,pod,svc,pvc
kubectl --context $KubeContext -n ticketmei rollout status deployment/payment --timeout=120s
kubectl --context $KubeContext -n ticketmei get pods -l app=payment -o wide
kubectl --context $KubeContext -n ticketmei get deployment payment -o jsonpath='{.spec.template.spec.containers[0].image}'
@'
from urllib.request import urlopen
with urlopen("http://payment:8004/metrics", timeout=5) as response:
    print(response.status)
'@ | kubectl --context $KubeContext -n ticketmei exec -i deployment/order -- python -
kubectl --context $KubeContext -n argocd get application ticketmei -o jsonpath='{.status.sync.status} {.status.health.status} {.status.sync.revision}'
```

Confirmar uma réplica pronta, PVC Bound, imagem efetiva e ArgoCD Synced/Healthy na revisão esperada. Um recurso pronto sem os cenários HTTP abaixo não encerra a validação.

Para acesso administrativo Kubernetes, abrir cada comando numa consola própria; manter o contexto preenchido nessas consolas. Terminar os forwards com Ctrl+C no fim:

```powershell
$KubeContext = '<contexto-confirmado-pela-Pessoa-3>'
if ($KubeContext.StartsWith('<')) { throw 'Preencher o contexto do cluster antes de continuar.' }
kubectl --context $KubeContext -n ticketmei port-forward --address 127.0.0.1 service/payment 18004:8004
```

```powershell
$KubeContext = '<contexto-confirmado-pela-Pessoa-3>'
if ($KubeContext.StartsWith('<')) { throw 'Preencher o contexto do cluster antes de continuar.' }
kubectl --context $KubeContext -n ticketmei port-forward --address 127.0.0.1 service/prometheus 19090:9090
```

Para os helpers da etapa 13.1, ajustar PaymentBaseUrl para http://127.0.0.1:18004 nesse ambiente; em Compose usar o endereço do acesso administrativo temporário acordado. Confirmar também OrderBaseUrl e o caminho normal via Gateway para o teste integrado. Os port-forwards não expõem Payment aos clientes como parte da arquitetura permanente.

## Cenários funcionais — repetir em cada ambiente

Usar os payloads/helpers do [roteiro Order–Payment](order-payment-integration.md), UUIDs novos por cenário e dados de teste. Pedidos diretos a Payment são diagnósticos e entram nas métricas; identificá-los separadamente dos pedidos gerados por Order.

| Caso | Procedimento e evidência exigida |
|---|---|
| Saúde/rede | /metrics responde dentro da rede; probes/health passam; registar imagem, réplica e volume usados. |
| Sucesso integrado | Repor error_rate=0 e delay_seconds=0; compra pelo caminho normal confirma apenas após SUCCESS. Validar Order e Notification conforme etapas 13/14. |
| Idempotência direta | POST /payments com UUID novo: 201/SUCCESS; repetir mesmo UUID/montante: 200 e objeto idêntico, incluindo id e processed_at. Não usar novo POST /orders como substituto deste retry. |
| Conflito/validação | Mesmo UUID com montante diferente: 409; pedido inválido: 422; o sucesso anterior permanece igual. |
| Falha determinística | Configurar error_rate=1 e delay_seconds=0; UUID novo devolve 500 com Payment FAILED. Validar tratamento Order/ausência de confirmação e publicação com evidência da Pessoa 1. |
| Atraso/reposição | Configurar error_rate=0 e delay_seconds=1; UUID novo reflete atraso; /metrics e configuração continuam responsivos. Repor ambos a zero e usar outro UUID. Não exigir timeout/CB com 1 s: esse cenário usa o perfil real da Pessoa 1. |
| Persistência | Guardar SUCCESS completo; Pessoa 3 recria apenas o contentor/Pod Payment conservando o mesmo volume/PVC. Antes de outro POST, captar métricas reiniciadas. Repetir UUID/montante: 200 com objeto original; testar nova gravação. |
| Estado após reinício | Antes de recriar, aplicar atraso não nulo. Depois, nova compra sem atraso artificial e configuração por omissão zero; métricas antigas não são persistidas. |

Recriação de Pod/contentor pertence à execução conjunta e deve ter procedimento concreto acordado com a Pessoa 3. Não apagar dados para demonstrar reinício. Não usar down -v, remover PVCs, limpar globalmente o cluster ou aplicar manifests paralelos ao GitOps. Se ocorrer timeout/cancelamento, interpretar segundo o contrato: não prometer que o pedido cancelado concluiu um pagamento; comprovar o resultado recuperado.

No fim, mesmo após falha do cenário, executar Set-TicketMEIFaults -ErrorRate 0 -DelaySeconds 0 com os helpers da etapa 13.1 e guardar a resposta. Parar apenas acessos/recursos temporários identificados; preservar os dados de teste necessários à evidência.

## Prometheus e interpretação das métricas

Não basta obter HTTP 200 de /metrics. No Prometheus do ambiente, verificar /api/v1/targets: alvo Payment ativo, health=up, lastError vazio e lastScrape posterior à entrega. Comparar scrapeUrl, job/instance/pod e confirmar apenas um alvo ativo por processo Payment esperado.

Consulta pela API, após confirmar o endereço (Compose normalmente 9090; Kubernetes via forward 19090):

```powershell
$PrometheusBaseUrl = 'http://127.0.0.1:9090' # Kubernetes via forward: http://127.0.0.1:19090
$targets = Invoke-RestMethod -Uri "$PrometheusBaseUrl/api/v1/targets"
$targets.data.activeTargets | Where-Object { $_.labels.job -eq 'payment' } |
    Select-Object health, lastScrape, lastError, scrapeUrl
$query = [uri]::EscapeDataString('up{job="payment"}')
Invoke-RestMethod -Uri "$PrometheusBaseUrl/api/v1/query?query=$query"
```

Com o app=payment e anotações acima, a descoberta Kubernetes atribui job=payment e namespace=ticketmei. Confirmar os labels efetivos; acrescentar namespace="ticketmei" às consultas Kubernetes quando necessário. Não adicionar esse filtro a Compose, que atualmente não atribui esse label ao Payment.

| Objetivo | PromQL |
|---|---|
| Recolha ativa | up{job="payment"} |
| Contagem por resposta | sum by (http_status) (payment_requests_total{job="payment"}) |
| Taxa HTTP 500 por segundo | sum(rate(payment_requests_total{job="payment",http_status="500"}[5m])) |
| Número de observações | sum(payment_processing_duration_seconds_count{job="payment"}) |
| Duração média em segundos | sum(rate(payment_processing_duration_seconds_sum{job="payment"}[5m])) / sum(rate(payment_processing_duration_seconds_count{job="payment"}[5m])) |
| Percentil 95 aproximado | histogram_quantile(0.95, sum by (le) (rate(payment_processing_duration_seconds_bucket{job="payment"}[5m]))) |

- [ ] Esperar pelo menos duas recolhas após gerar tráfego para consultar rate; guardar também contagens antes/depois. Sem tráfego, a média pode ser NaN e um percentil não tem significado.
- [ ] Captar incrementos por 200/201/409/422/500 num período controlado, incluindo retries e pedidos diretos identificados. HTTP 200 recupera sucesso; não significa nova cobrança.
- [ ] No mesmo processo, comparar a soma dos contadores com o count do histograma. Ambos incluem todos os POST /payments, até validação/lock/atraso, medidos até ao início dos headers; cancelamentos anteriores à resposta ficam excluídos.
- [ ] Demonstrar que configuração e scraping não incrementam os pedidos. Fazer esta comparação sem tráfego concorrente de Order.
- [ ] Demonstrar o atraso com diferença de sum/count numa janela isolada; os buckets/p95 são aproximações, não um cronómetro exato de cada pedido.
- [ ] Após reinício, esperar nova recolha e distinguir reset do processo de perda de dados SQLite. Usar rate para taxas com resets; não somar séries antigas de Pods como se fossem contagens do processo atual.
- [ ] Verificar no Grafana datasource e consultas efetivos; não considerar painel vazio como prova de ausência de falhas. Novos dashboards continuam com a Pessoa 3.

500 é um resultado HTTP, que pode representar FAILED simulado ou erro técnico; métricas sem UUID não distinguem por si só essas causas nem comprovam unicidade de cobrança. Usar respostas e logs correlacionados. OPEN deve reduzir chamadas a Payment conforme etapa 13; o seu estado é medido em Order, não inferido só pela taxa de 500 de Payment.

## Registo e critérios de conclusão

Duplicar esta tabela por execução, ligando evidências sem credenciais. Estados permitidos: não executado, bloqueado por pré-requisito, aprovado, reprovado.

| Verificação | Compose | Kubernetes | Evidência a guardar |
|---|---|---|---|
| Infraestrutura, rede e saúde | Não executado | Não executado | Revisão/configuração, imagem, recursos e acesso interno. |
| Persistência e escrita UID 10001 | Não executado | Não executado | Volume/PVC, resposta anterior/posterior à recriação. |
| Falhas, atraso e reposição | Não executado | Não executado | Pedidos/respostas, tempos e reposição final. |
| Idempotência, 409 e 422 | Não executado | Não executado | UUID/montante e objetos completos. |
| Targets e métricas Prometheus | Não executado | Não executado | Alvos, labels, recolhas, consultas e valores antes/depois. |
| Checkout e Notification | Não executado | Não executado | Evidência causal de Order/Payment/produtor/consumidor conforme etapas 13/14. |
| Pipeline e GitOps | Não executado | Não executado | Execução CI, imagem publicada; no cluster, revisão ArgoCD e imagem efetiva. |

Registar ainda data/fuso, participantes, cluster/contexto, perfil CB, topologia RabbitMQ e limitações encontradas. Segmentar resultados: Payment isolado pode passar mesmo com checkout bloqueado, mas isso não conclui a etapa 15.

**15.1 preparada:** documento, checklist e entrega técnica revistos. **15 concluída:** ambos os ambientes executam Payment integrado e recolhem as métricas, com resultados/evidências registados e dependências das etapas 13/14 satisfeitas. As etapas 13, 14 e 15 permanecem pendentes nesta preparação. O ensaio de carga da etapa 16 não foi antecipado.

OpenAI Codex apoiou a preparação e revisão documental. Não contactou a Pessoa 3 nem concluiu validações de runtime nesta etapa. Durante a edição houve uma tentativa inadvertida de inspeção via exec: Compose indicou Order parado e kubectl rejeitou os argumentos antes de contactar o cluster. Nenhum serviço foi arrancado ou alterado; os seis blocos PowerShell finais foram apenas analisados sintaticamente.
