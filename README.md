# TicketMEI

Plataforma de venda de bilhetes para eventos, construída com uma arquitetura de microsserviços.

O sistema permite consultar eventos e iniciar compras de bilhetes. Cada compra gera uma notificação assíncrona. Corre em Docker Compose para desenvolvimento e em Kubernetes para implementação, com CI/CD através de GitHub Actions e Argo CD, rate limiting com Redis e monitorização com Prometheus e Grafana.

## Índice

- [Arquitetura](#arquitetura)
- [Estrutura do repositório](#estrutura-do-repositório)
- [Pré-requisitos](#pré-requisitos)
- [Início rápido com Docker Compose](#início-rápido-com-docker-compose)
- [Implementação em Kubernetes](#implementação-em-kubernetes)
- [CI/CD](#cicd)
- [Serviços](#serviços)
- [Monitorização](#monitorização)
- [Testes](#testes)
- [Dados persistentes](#dados-persistentes)
- [Desenvolvimento local](#desenvolvimento-local)
- [Resolução de problemas](#resolução-de-problemas)
- [Limitações conhecidas](#limitações-conhecidas)
- [Utilização de IA](#utilização-de-ia)
- [Autores](#autores)

## Arquitetura

Todo o tráfego externo entra pelo **API Gateway**, que comunica de forma síncrona (HTTP) com o Catalog e o Order. O Order e o Notification comunicam de forma assíncrona através do RabbitMQ. Cada serviço acede apenas aos seus próprios dados.

| Componente | Responsabilidade | Tecnologia |
|---|---|---|
| API Gateway | Ponto de entrada, encaminhamento e rate limiting de `POST /orders` | FastAPI, httpx, Redis |
| Catalog | Metadados dos eventos (nome, local, data, preço base) | FastAPI, Pydantic, Faker |
| Order | Criação e consulta de compras; publicação de `OrderCreated` | FastAPI, SQLite, aio-pika |
| Notification | Consumo de `OrderCreated` e simulação do envio de email (100 ms) | FastAPI, aio-pika |
| RabbitMQ | Fila durável `order_created` entre Order e Notification | RabbitMQ 3.13 |
| Redis | Contadores partilhados do rate limiter | Redis 7.4 |
| Prometheus / Grafana | Recolha de métricas e dashboards | Prometheus 2.50, Grafana 10.3 |

Os serviços usam Python 3.13 nas imagens Docker.

## Estrutura do repositório

```text
.
├── api-gateway/            # Serviço API Gateway
├── catalog/                # Serviço Catalog
├── order/                  # Serviço Order
├── notification/           # Serviço Notification
├── rabbitmq/               # Plugins do RabbitMQ (Compose)
├── grafana/provisioning/   # Datasource e dashboards do Grafana (Compose)
├── k6/                     # Testes de carga
├── k8s/                    # Manifestos Kubernetes, sincronizados pelo Argo CD
├── argocd/                 # AppProject e Application do Argo CD
├── docs/                   # Documentação complementar
├── .github/workflows/      # Pipeline CI/CD
├── docker-compose.yml      # Stack completa para desenvolvimento
└── prometheus.yml          # Configuração do Prometheus (Compose)
```

## Pré-requisitos

- [Docker Desktop](https://docs.docker.com/desktop/) com contentores Linux.
- Para Kubernetes: Kubernetes ativado no Docker Desktop e `kubectl`. Foi validado com o provisionador Kubeadm, num nó, com Kubernetes v1.36.1.

Os comandos deste documento são executados na raiz do repositório. Os blocos `powershell` destinam-se ao Windows PowerShell. Os blocos `bash` destinam-se a Git Bash, Linux ou macOS.

## Início rápido com Docker Compose

1. Crie um ficheiro `.env` na raiz com as credenciais do RabbitMQ. O ficheiro é ignorado pelo Git.

   ```dotenv
   RABBITMQ_USER=ticketmei
   RABBITMQ_PASSWORD=escolha-uma-password
   ```

   Se o volume `rabbitmq-data` já existir, use as credenciais com que foi criado. Alterar o `.env` não altera os utilizadores de um broker existente.

2. Construa e inicie a stack:

   ```bash
   docker compose up -d --build --wait
   docker compose ps
   ```

3. Faça uma compra através do Gateway.

   PowerShell:

   ```powershell
   Invoke-RestMethod http://localhost:8000/events | Select-Object -First 3
   $corpo = @{ event_id = 1; quantity = 2; email = "cliente@example.com" } | ConvertTo-Json
   Invoke-RestMethod -Method Post -Uri http://localhost:8000/orders `
       -ContentType application/json -Body $corpo
   docker compose logs notification | Select-String "Notification sent"
   ```

   Bash (Git Bash, Linux, macOS):

   ```bash
   curl http://localhost:8000/events
   curl -i -X POST http://localhost:8000/orders \
     -H "Content-Type: application/json" \
     -d '{"event_id": 1, "quantity": 2, "email": "cliente@example.com"}'
   docker compose logs notification | grep "Notification sent"
   ```

   O Order responde `202 Accepted` com a compra no estado `PENDING`, e o Notification regista `Notification sent: order_id=<id> status=SENT`.

### Endereços

| Serviço | Endereço |
|---|---|
| API Gateway | <http://localhost:8000> |
| Catalog | <http://localhost:8001> |
| Order | <http://localhost:8002> |
| Notification (métricas) | <http://localhost:8003/metrics> |
| RabbitMQ Management | <http://localhost:15672> |
| RabbitMQ (métricas) | <http://localhost:15692/metrics> |
| Prometheus | <http://localhost:9090> (targets em `/targets`) |
| Grafana | <http://localhost:3000> (primeiro acesso: `admin`/`admin`) |
| cAdvisor | <http://localhost:8080> |

### Parar a stack

```bash
docker compose down      # mantém os volumes
docker compose down -v   # remove também os volumes e os dados
```

## Implementação em Kubernetes

Os manifestos em [k8s/](./k8s/) criam todos os componentes no namespace `ticketmei`. O Argo CD acompanha a branch `main`, aplica automaticamente as alterações à pasta `k8s/` e corrige desvios (`selfHeal`) e recursos removidos (`prune`). Não são necessários comandos `kubectl apply` depois da configuração inicial.

### 1. Preparar o cluster e os Secrets

As credenciais do RabbitMQ não estão no repositório. Crie o namespace e os dois Secrets a partir do `.env`:

```powershell
kubectl config use-context docker-desktop
kubectl apply -f k8s/namespace.yaml

Get-Content .env | ForEach-Object {
    if ($_ -match '^\s*(RABBITMQ_USER|RABBITMQ_PASSWORD)\s*=\s*(.*)\s*$') {
        Set-Item "Env:$($Matches[1])" $Matches[2].Trim().Trim('"').Trim("'")
    }
}
$user = [uri]::EscapeDataString($env:RABBITMQ_USER)
$pass = [uri]::EscapeDataString($env:RABBITMQ_PASSWORD)

kubectl create secret generic rabbitmq-credentials -n ticketmei `
    --from-literal=username=$env:RABBITMQ_USER `
    --from-literal=password=$env:RABBITMQ_PASSWORD `
    --dry-run=client -o yaml | kubectl apply -f -
kubectl create secret generic rabbitmq-connection -n ticketmei `
    --from-literal=RABBITMQ_URL="amqp://${user}:${pass}@rabbitmq:5672/" `
    --dry-run=client -o yaml | kubectl apply -f -

Remove-Item Env:RABBITMQ_USER, Env:RABBITMQ_PASSWORD
Remove-Variable user, pass
```

| Secret | Chaves | Usado por |
|---|---|---|
| `rabbitmq-credentials` | `username`, `password` | RabbitMQ |
| `rabbitmq-connection` | `RABBITMQ_URL` | Order, Notification |

Se um Secret mudar com os pods já em execução, reinicie o Deployment correspondente (`kubectl rollout restart deployment/<nome> -n ticketmei`).

### 2. Instalar o Argo CD e registar a aplicação

```powershell
kubectl create namespace argocd --dry-run=client -o yaml | kubectl apply -f -
kubectl apply --server-side --force-conflicts -n argocd `
    -f https://raw.githubusercontent.com/argoproj/argo-cd/v3.6.1/manifests/install.yaml
kubectl rollout status deployment/argocd-server -n argocd --timeout=300s

kubectl apply -f argocd/project.yaml
kubectl apply -f argocd/application.yaml
kubectl get applications -n argocd
```

A aplicação `ticketmei` deve ficar `Synced` e `Healthy` alguns minutos depois. O cluster descarrega as imagens de `ghcr.io/bluedark67/ticketmei-*`.

Para abrir a interface do Argo CD em <https://localhost:8080>, fazer port-forward ativo.

```powershell
kubectl port-forward -n argocd service/argocd-server 8080:443
```

Obter a password inicial do utilizador `admin`:

```powershell
$b64 = kubectl get secret argocd-initial-admin-secret -n argocd -o jsonpath="{.data.password}"
[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b64))
```

Para alterar a password (em <https://localhost:8080>), User Info -> Uptade password.

### 3. Verificar a implementação

```powershell
kubectl get pods,services,pvc -n ticketmei
```

| Serviço | Endereço |
|---|---|
| API Gateway | <http://localhost:30080> |
| Prometheus | <http://localhost:30090> |
| Grafana | <http://localhost:30300> |

Os restantes serviços são `ClusterIP` e ficam acessíveis com port-forward, por exemplo `kubectl port-forward -n ticketmei service/rabbitmq 15672:15672`.

Para testar uma compra de ponta a ponta:

```powershell
$corpo = @{ event_id = 1; quantity = 1; email = "cliente@example.com" } | ConvertTo-Json
$compra = Invoke-RestMethod -Method Post -Uri http://localhost:30080/orders `
    -ContentType application/json -Body $corpo
$compra | Format-List
kubectl logs -n ticketmei deployment/notification --since=5m |
    Select-String -SimpleMatch $compra.order_id
```

Para confirmar o rate limiter (o sexto pedido no mesmo minuto recebe `429`):

```powershell
1..6 | ForEach-Object {
    try {
        (Invoke-WebRequest -UseBasicParsing -Method Post -Uri http://localhost:30080/orders `
            -ContentType application/json -Body $corpo).StatusCode
    } catch {
        [int]$_.Exception.Response.StatusCode
    }
}
```

### Recursos implementados

| Componente | Tipo | Réplicas | Service | Configuração |
|---|---|---|---|---|
| `api-gateway` | Deployment | 2 | NodePort 30080 | URLs internas, Redis, limites do rate limiter |
| `catalog` | Deployment | 2 | ClusterIP 8001 | ConfigMap `catalog-events` |
| `order` | Deployment (`Recreate`) | 1 | ClusterIP 8002 | Secret `rabbitmq-connection`, PVC `order-data` |
| `notification` | Deployment | 1 | ClusterIP 8003 | Secret `rabbitmq-connection` |
| `rabbitmq` | StatefulSet | 1 | ClusterIP 5672, 15672, 15692 | Secret `rabbitmq-credentials`, ConfigMap de plugins |
| `redis` | Deployment (com `redis_exporter`) | 1 | ClusterIP 6379, 9121 | Sem persistência |
| `prometheus` | Deployment | 1 | NodePort 30090 | ConfigMap, RBAC, PVC |
| `grafana` | Deployment | 1 | NodePort 30300 | ConfigMaps de provisioning e dashboards, PVC |

As startup, readiness e liveness probes usam `/metrics`. Com duas réplicas, o Gateway partilha os contadores do rate limiter através do Redis.

### Terminar a execução

Termine os `kubectl port-forward` ativos.

Com Argo CD ativo, o `selfHeal` repõe os dados a partir do Git em poucos segundos. Por isso, o primeiro passo em qualquer das opções é remover a Application. Isto não apaga os workloads, só deixa o Argo CD de os gerir (a Application não tem o finalizer de cascade):

```powershell
kubectl delete application ticketmei -n argocd
```

**Pausar (mantém os dados).** Pára todos os pods, mas preserva os PVCs (compras, mensagens do RabbitMQ, métricas do Prometheus e estado do Grafana) e os Secrets:

```powershell
kubectl scale deployment --all --replicas=0 -n ticketmei
kubectl scale statefulset --all --replicas=0 -n ticketmei
kubectl get pods -n ticketmei
```

Para retomar, registe a Application outra vez. O Argo CD sincroniza a partir do Git e repõe as réplicas definidas nos manifestos:

```powershell
kubectl apply -f argocd/application.yaml
kubectl get applications -n argocd -w
```

## CI/CD

O workflow [ci.yml](./.github/workflows/ci.yml) corre em cada `push`, `pull_request`.

| Job | Função |
|---|---|
| `compose-and-k6` | Valida o `docker-compose.yml`, constrói as imagens, inicia a stack e corre os testes k6 |
| `detect-service-changes` | Identifica os serviços alterados (`api-gateway/`, `catalog/`, `order/`, `notification/`) |
| `publish-service-images` | Constrói só as imagens alteradas e publica-as em `ghcr.io/<owner>/ticketmei-<serviço>:sha-<Git SHA>` |
| `update-kubernetes-image-tags` | Atualiza a imagem nos Deployments correspondentes em `k8s/` e faz commit na branch |

Em pull requests, as imagens são construídas mas não publicadas. Uma execução manual (`workflow_dispatch`) constrói e publica as quatro imagens.

Para demonstrar uma atualização automática:

1. Altere o código de um serviço e faça push para `main`.
2. Acompanhe o workflow no separador **Actions** do GitHub.
3. Depois do commit `chore(k8s): update service images to sha-…`, o Argo CD deteta a alteração (por omissão, a cada 3 minutos) e faz o rolling update. Pode forçar a deteção com **Refresh** na interface.
4. Confirme a nova imagem:

   ```powershell
   kubectl get pods -n ticketmei -w
   kubectl get deployment api-gateway -n ticketmei -o jsonpath="{..image}"
   ```

## Serviços

### API Gateway

| Método | Endpoint | Descrição |
|---|---|---|
| GET | `/events` | Encaminha para `Catalog /events`. Devolve `502` se o Catalog responder com erro e `503` se estiver indisponível |
| POST | `/orders` | Aplica o rate limiter e encaminha para `Order /orders`. Devolve `503` se o Order estiver indisponível |
| GET | `/metrics` | Métricas Prometheus |

**Rate limiter.** O endpoint `POST /orders` está limitado a 5 pedidos por janela fixa de 60 segundos por IP de cliente. Um script Lua incrementa o contador no Redis e define o tempo de expiração de forma atómica. Acima do limite, o Gateway responde `429 Too Many Requests` com o cabeçalho `Retry-After`. Se o Redis estiver indisponível, responde `503`.

| Variável | Omissão | Descrição |
|---|---|---|
| `CATALOG_URL` | `http://localhost:8001` | URL do Catalog |
| `ORDER_URL` | `http://localhost:8002` | URL do Order |
| `REDIS_URL` | `redis://redis:6379/0` | URL do Redis |
| `RATE_LIMIT_REQUESTS` | `5` | Pedidos permitidos por janela |
| `RATE_LIMIT_WINDOW_SECONDS` | `60` | Duração da janela, em segundos |

| Métrica | Tipo | Labels |
|---|---|---|
| `gateway_requests_total` | Counter | `method`, `endpoint`, `http_status` |
| `gateway_request_duration_seconds` | Histogram | `endpoint` |

Mais detalhes sobre o Gateway e o Order em [docs/pessoa1-gateway-order.md](./docs/pessoa1-gateway-order.md).

### Catalog

| Método | Endpoint | Descrição |
|---|---|---|
| GET | `/events` | Lista de todos os eventos |
| GET | `/events/{id}` | Detalhe de um evento. Devolve `404` se não existir e `422` se o ID não for um inteiro positivo |
| GET | `/metrics` | Métricas Prometheus |

Cada evento tem `id`, `name`, `venue_type`, `venue`, `description`, `city`, `date` (com fuso horário), `base_price` (decimal serializado como string) e `total_tickets`.

Os eventos são lidos de `data/events.json` no arranque e mantidos em memória:

- **Docker Compose:** se o ficheiro não existir ou tiver menos de 20 eventos válidos, um seeder gera 100 eventos fictícios com Faker. O ficheiro gerado não é versionado e cada contentor novo gera os seus próprios dados.
- **Kubernetes:** a ConfigMap `catalog-events` monta um conjunto fixo de 100 eventos, partilhado pelas duas réplicas. Para atualizar os dados, aplique a ConfigMap e reinicie o Deployment (montagens com `subPath` não são atualizadas automaticamente).

O código segue uma organização em camadas: `controller/`, `services/`, `repositories/`, `model/`, `factories/`, `seeds/` e `monitoring/`.

| Métrica | Tipo | Labels |
|---|---|---|
| `catalog_requests_total` | Counter | `endpoint`, `http_status` |
| `catalog_request_duration_seconds` | Histogram | `endpoint` |

### Order

| Método | Endpoint | Descrição |
|---|---|---|
| POST | `/orders` | Cria uma compra no estado `PENDING` e publica `OrderCreated`. Devolve `202 Accepted` |
| GET | `/orders/{order_id}` | Detalhe de uma compra (UUID). Devolve `404` se não existir |
| GET | `/metrics` | Métricas Prometheus |

Corpo de `POST /orders`:

```json
{
  "event_id": 1,
  "quantity": 2,
  "email": "cliente@example.com",
  "customer_id": "opcional, UUID"
}
```

A compra guardada tem `order_id`, `customer_id`, `event_id`, `quantity`, `email`, `created_at`, `total_amount` e `status` (`PENDING`, `CONFIRMED`, `CANCELLED` ou `FAILED`).

- Pedidos inválidos ou acima de `MAX_TICKETS_PER_ORDER` bilhetes devolvem `422`.
- A compra é gravada como `PENDING` antes de ser publicada no RabbitMQ.
- Se a publicação falhar, a compra passa a `FAILED` e o serviço devolve `503`.
- O `total_amount` é calculado com o preço fixo `TICKET_PRICE_EUR`.

| Variável | Omissão | Descrição |
|---|---|---|
| `RABBITMQ_URL` | `amqp://guest:guest@rabbitmq:5672/` | Ligação ao RabbitMQ |
| `RABBITMQ_QUEUE` | `order_created` | Fila de publicação |
| `MAX_TICKETS_PER_ORDER` | `10` | Máximo de bilhetes por compra |
| `TICKET_PRICE_EUR` | `10.00` | Preço por bilhete |
| `ORDER_DATABASE_PATH` | `data/orders.db` | Ficheiro SQLite (`/var/lib/order/orders.db` em Compose e Kubernetes) |

| Métrica | Tipo | Labels |
|---|---|---|
| `orders_initiated_total` | Counter | `status` |
| `order_requests_total` | Counter | `method`, `endpoint`, `http_status` |
| `order_request_duration_seconds` | Histogram | `endpoint` |

### Notification

O Notification não tem API de negócio, só `GET /metrics`. Quando arranca, liga-se ao RabbitMQ e consome a fila `order_created` com `prefetch_count=1`. Para cada mensagem:

1. Valida a mensagem com o modelo `OrderCreated`.
2. Simula o envio do email durante 100 ms.
3. Regista `Notification sent: order_id=<id> status=SENT` no log e confirma a
   mensagem (`ack`).

Mensagens inválidas e falhas de processamento são rejeitadas sem nova tentativa (`reject(requeue=False)`). Se não conseguir ligar ao RabbitMQ no arranque, o serviço termina. Depois do arranque, `connect_robust()` restabelece a ligação automaticamente.

Contrato da mensagem publicada pelo Order:

```json
{ "type": "OrderCreated", "order_id": "<UUID>", "email": "cliente@example.com" }
```

| Variável | Omissão | Descrição |
|---|---|---|
| `RABBITMQ_URL` | (obrigatória) | Ligação ao RabbitMQ |
| `RABBITMQ_QUEUE` | `order_created` | Fila consumida |

| Métrica | Tipo | Labels |
|---|---|---|
| `notifications_processed_total` | Counter | `status` (`SENT`, `FAILED`) |
| `notification_processing_duration_seconds` | Histogram | — |

## Monitorização

O Prometheus recolhe métricas a cada 5 segundos.

| Origem | Docker Compose | Kubernetes |
|---|---|---|
| Serviços da aplicação | Jobs estáticos `api-gateway`, `catalog`, `order`, `notification` | Job `ticketmei-pods`, que descobre os pods com annotations `prometheus.io/*` |
| RabbitMQ, métricas da fila | Job `rabbitmq` (`/metrics/detailed`) | Job `rabbitmq` (`/metrics/detailed`) |
| RabbitMQ, métricas agregadas | Job `rabbitmq-overview` (`/metrics`) | Job `ticketmei-pods` (annotations do StatefulSet) |
| Redis | — | Job `ticketmei-pods` (`redis_exporter`) |
| Contentores | cAdvisor | cAdvisor do kubelet, através da API do Kubernetes |

O Grafana configura automaticamente a datasource Prometheus e os dashboards da pasta **Monitoring**:

| Dashboard | Conteúdo | Ambientes |
|---|---|---|
| TicketMEI Metrics | RPS, latência p95/p99 e taxa de erros HTTP do Gateway, Catalog e Order; compras por estado; notificações por estado e duração; mensagens na fila `order_created` | Compose, Kubernetes |
| RabbitMQ-Overview | Dashboard oficial do RabbitMQ ([ID 10991](https://grafana.com/grafana/dashboards/10991), revisão 14): mensagens, débito, filas, ligações, canais e recursos do nó | Compose, Kubernetes |
| TicketMEI Kubernetes | Estado dos targets, CPU e memória por pod, throttling e métricas do Redis | Kubernetes |

O dashboard RabbitMQ-Overview filtra os dados pelas variáveis `namespace` e `rabbitmq_cluster`, que vêm da métrica `rabbitmq_identity_info`. No Compose, o job `rabbitmq-overview` acrescenta a label `namespace="ticketmei"` para o dashboard funcionar igual nos dois ambientes.

### Atualizar os dashboards no Kubernetes

O Argo CD ignora ficheiros `*.json` em `k8s/`, por isso os dashboards estão incluídos em ConfigMaps. Depois de alterar um JSON, regenere a ConfigMap correspondente:

| ConfigMap | Ficheiro | Origem |
|---|---|---|
| `grafana-dashboards` | `k8s/grafana/dashboards-configmap.yaml` | `grafana/provisioning/dashboards/ticketmei.json`, `k8s/grafana/dashboards/ticketmei-kubernetes.json` |
| `grafana-dashboard-rabbitmq` | `k8s/grafana/rabbitmq-dashboard-configmap.yaml` | `grafana/provisioning/dashboards/rabbitmq-overview.json` |

```powershell
# Obrigatório no PowerShell 5.1: sem isto, os acentos dos dashboards ficam corrompidos
[Console]::OutputEncoding = [Text.Encoding]::UTF8

# grafana-dashboards
$manifest = kubectl create configmap grafana-dashboards -n ticketmei `
    --from-file=ticketmei.json=grafana/provisioning/dashboards/ticketmei.json `
    --from-file=ticketmei-kubernetes.json=k8s/grafana/dashboards/ticketmei-kubernetes.json `
    --dry-run=client -o yaml
[IO.File]::WriteAllText("$PWD\k8s\grafana\dashboards-configmap.yaml", ($manifest -join "`n") + "`n")

# grafana-dashboard-rabbitmq (JSON compacto, mantém a annotation ServerSideApply)
python -c "import json; d=json.load(open('grafana/provisioning/dashboards/rabbitmq-overview.json', encoding='utf-8')); head='''apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: grafana-dashboard-rabbitmq\n  namespace: ticketmei\n  annotations:\n    argocd.argoproj.io/sync-options: ServerSideApply=true\ndata:\n  rabbitmq-overview.json: |\n    '''; open('k8s/grafana/rabbitmq-dashboard-configmap.yaml', 'w', encoding='utf-8', newline='\n').write(head + json.dumps(d, ensure_ascii=False, separators=(',', ':')) + '\n')"
```

## Testes

### Testes de carga (k6)

O script [k6/load-test.js](./k6/load-test.js) corre no CI e pode ser executado localmente com a stack Compose iniciada:

```bash
docker compose --profile testing run --rm k6
```

Os cenários correm em sequência (cerca de 6 min 30 s no total, abaixo do limite de 7 minutos definido para a demonstração), para que a carga de um não afete as medições do seguinte:

| Cenário | Endpoint | Início | Carga | Thresholds |
|---|---|---|---|---|
| `events` | `GET /events` | 0 s | Rampa até 50 VUs, 4 min (2 min a subir, 1 min 30 s estável, 30 s a descer) | p95 < 10 s; mais de 99% de checks |
| `orders` | `POST /orders` | 4 min 30 s | 1 VU, uma compra a cada 15 s, durante 1 min (4 compras) | p95 < 2 s; `202`, `PENDING`, `order_id` e valores devolvidos |
| `rate_limit` | `POST /orders` | 5 min 40 s | 6 pedidos em paralelo | Pelo menos um `429`; todas as respostas `422` ou `429` |
| `queue_burst` | `POST /orders` **direto no Order** | 5 min 55 s | 20 compras/s durante 30 s (600 compras) | Mais de 95% de respostas `202` |

O cenário `rate_limit` usa pedidos inválidos (`quantity: 0`). Os pedidos dentro do limite são rejeitados pelo Order com `422`, e o excedente pelo Gateway com `429`. Assim, o teste não cria compras.

O cenário `queue_burst` serve para demonstrar o painel **Mensagens na fila order_created**. Em funcionamento normal a fila está sempre perto de 0: o Notification processa cerca de 10 mensagens/s (100 ms cada) e o rate limiter só deixa passar 5 compras por minuto pelo Gateway. Por isso, este cenário envia as compras diretamente ao Order, a cerca de 20/s. A fila sobe durante os 30 s da rajada e esvazia cerca de 30 s depois. O cenário só corre quando `ORDER_URL` está definido; o serviço `k6` do Compose define `ORDER_URL=http://order:8002`.

Para correr o k6 contra o cluster, defina `BASE_URL`. Para incluir o `queue_burst`, abra primeiro um port-forward para o Order num terminal à parte (o `--address 0.0.0.0` permite ao contentor do k6 alcançá-lo) e defina também `ORDER_URL`:

```powershell
kubectl port-forward --address 0.0.0.0 -n ticketmei svc/order 8002:8002
```

PowerShell:

```powershell
Get-Content k6/load-test.js | docker run --rm -i -e BASE_URL=http://host.docker.internal:30080 -e ORDER_URL=http://host.docker.internal:8002 grafana/k6:0.54.0 run -
```

Bash:

```bash
docker run --rm -i -e BASE_URL=http://host.docker.internal:30080 -e ORDER_URL=http://host.docker.internal:8002 grafana/k6:0.54.0 run - < k6/load-test.js
```

Sem `ORDER_URL` (e sem o port-forward), os outros três cenários correm normalmente e o `queue_burst` é ignorado.

#### Erros propositados (painel "Taxa de erros HTTP")

Para que o painel **Taxa de erros HTTP (4xx + 5xx)** mostre valores durante o teste, cada cenário injeta erros 4xx controlados:

| Cenário | Erro propositado | Resposta | Linha do painel afetada |
|---|---|---|---|
| `events` | 5% dos pedidos pedem `GET /events/999999` (evento inexistente) | `404` | API Gateway e Catalog |
| `orders` | O cliente consulta o estado da compra 1×/s durante os 15 s de espera (60 consultas no total); 1 em cada 20 pede `GET /orders/00000000-…` (compra inexistente). Cerca de 5% dos pedidos ao Order. As consultas não passam pelo rate limiter | `404` | API Gateway e Order |
| `rate_limit` | Já existente: pedidos inválidos e excesso de pedidos | `422` e `429` | API Gateway e Order |
| `queue_burst` | 5% das compras pedem 99 bilhetes | `422` | Order |

Estes pedidos usam a tag `type: error` e o k6 trata o código esperado como sucesso, por isso não contam para `http_req_failed` nem fazem falhar os thresholds. A fração é definida por `ERROR_RATIO` (por omissão `0.05`); `ERROR_RATIO=0` desativa a injeção, por exemplo com `-e ERROR_RATIO=0` no `docker run` ou no `command` do serviço `k6`.

### Testes unitários

```bash
# Order (pytest)
cd order
python -m pip install -r requirements.txt pytest httpx
python -m pytest tests -v
cd ..

# Notification (scripts executados como módulos)
cd notification
python -m pip install -r requirements.txt
python -m tests.test_order_created
python -m tests.test_notification
python -m tests.test_order_created_consumer
cd ..
```

Os testes do Notification não precisam de RabbitMQ. Os tracebacks dos casos de falha simulados são esperados.

## Dados persistentes

| Componente | Dados | Kubernetes | Docker Compose |
|---|---|---|---|
| Order | Compras (SQLite) | PVC `order-data` (1 GiB) | Volume `order-data` |
| RabbitMQ | Estado do broker e mensagens duráveis | PVC `data-rabbitmq-0` (1 GiB), retido se o StatefulSet for removido | Volume `rabbitmq-data` |
| Prometheus | Séries temporais (7 dias no Kubernetes) | PVC `prometheus-data` (2 GiB) | Volume `prometheus-data` |
| Grafana | Utilizadores e estado | PVC `grafana-data` (1 GiB) | Volume `grafana-data` |

O Gateway não guarda estado. O Redis guarda apenas contadores temporários, sem persistência em disco. O Catalog lê os eventos de um ficheiro, e o Notification não guarda dados de negócio.

## Utilização de IA

O enunciado permite a utilização de ferramentas de IA, desde que identificadas.

| Ferramenta | Utilização |
|---|---|
| OpenAI Codex | Apoio ao desenvolvimento e à validação do Catalog e do Notification, e aos respetivos manifestos Kubernetes e à documentação |
| GitHub Copilot | Coautor dos commits automáticos de atualização das imagens em `k8s/` |
| Claude Code | Análise da conformidade com o enunciado, importação do dashboard RabbitMQ-Overview, desenvolcimento dos testes k6 e documentação |

## Autores

| Nome | Número |
|---|---|
| Guilherme Pedro | 2124623 |
| Jorge Jesus | 2120022 |
| Leonardo Ferreira | 2122422 |
