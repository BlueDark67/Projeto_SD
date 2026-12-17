# TicketMEI

Plataforma de venda de bilhetes para eventos, construída com uma arquitetura de microsserviços.

O sistema permite consultar eventos e iniciar compras de bilhetes, com notificações assíncronas através de RabbitMQ. A infraestrutura da Parte I usa Docker Compose e Kubernetes, com CI/CD através de GitHub Actions e Argo CD, rate limiting com Redis e monitorização com Prometheus e Grafana.

## Estado da Parte II — Fase 1

O Payment está integrado no Order, no Compose, no Kubernetes, no Prometheus/Grafana e no pipeline CI/CD. O Order chama `POST /payments` com circuit breaker e retry com jitter; só publica `OrderCreated` (outbox transacional, `orders.exchange`) depois de o pagamento ser confirmado.

| Entrega | Estado e referência |
|---|---|
| Payment | Implementado ([API, testes, falhas e métricas](#payment)); 99 testes. |
| Contratos | [API HTTP](docs/payment-api-contract.md) e [persistência/idempotência](docs/payment-storage-design.md); o `order_id` é a chave de idempotência. |
| Order–Payment | Implementado: [circuit breaker, retry e respostas](#order); [roteiro de integração](docs/order-payment-integration.md). |
| Notification | Consome `OrderCreated` publicado após o pagamento; [roteiro](docs/payment-notification-validation.md). |
| Infraestrutura e métricas | Payment no Compose, em `k8s/payment/` (Service ClusterIP e NetworkPolicy), no Prometheus, no Grafana e no CI/GHCR; [checklist](docs/payment-infrastructure-validation.md). |
| Teste de carga | [k6/load-test.js](./k6/load-test.js), descrito em [como o correr e os resultados](#teste-de-carga-k6-da-parte-ii-circuit-breaker); [roteiro](docs/payment-load-test-validation.md). |

Responsabilidades: a Pessoa 1 ficou com Order/CB/retry, a Pessoa 2 com Catalog/Notification/Payment e a Pessoa 3 com infraestrutura/monitorização/k6.

Payment disponibiliza `POST /payments`, `POST /payments/orders/{order_id}/cancel`, `GET /payments/orders/{order_id}` (consulta só de leitura: `SUCCESS`, `FAILED`, `PROCESSING` ou `NOT_FOUND`, ver [contrato](docs/payment-api-contract.md#consulta-get-paymentsordersorder_id)), `POST /payments/configure-faults` e `GET /metrics` na porta interna 8004 (`http://payment:8004`), sem exposição externa no Kubernetes. A configuração substitui `error_rate` (0 a 1) e `delay_seconds` (≥ 0); ambos a zero repõem o funcionamento normal, sem reiniciar o serviço. As métricas são `payment_requests_total{http_status}` e `payment_processing_duration_seconds`.

### Integrações pendentes de Payment

Etapa 13.1 preparada: [documento e roteiro de integração com Order](docs/order-payment-integration.md), para partilhar com a Pessoa 1. A integração real da etapa 13 aguarda a branch/commit com o novo cliente Payment e CB/retries, respetivos parâmetros e execução dos cenários conjuntos. Preparar o documento não conclui a integração. GET /metrics já expõe payment_requests_total e payment_processing_duration_seconds.

A porta 8004 é a convenção local proposta. O endereço interno e a integração em Compose/Kubernetes serão alinhados com a Pessoa 3; esta versão não altera infraestrutura ou CI/CD.

Consultar o [contrato HTTP](docs/payment-api-contract.md) e o [desenho de persistência e idempotência](docs/payment-storage-design.md), ainda como propostas para alinhamento com o grupo.

Preparação da etapa 15.1: [documento e checklist de Compose, Kubernetes e métricas](docs/payment-infrastructure-validation.md) disponíveis para a Pessoa 3. A etapa 15 continua pendente da entrega da infraestrutura e validação conjunta; nenhuma configuração de infraestrutura foi alterada nesta preparação.

### Teste de carga de Payment

O [roteiro de participação no ensaio](docs/payment-load-test-validation.md) define a entrega da Pessoa 3: 50 POST /orders/s pelo Gateway, referência normal, 120 s de degradação por erros (error_rate=0.8, delay_seconds=0) ou atraso (error_rate=0, delay_seconds=10), e recuperação após reposição de ambos a zero. Cada perfil corresponde a uma execução independente. Durações de referência/recuperação e capacidade do gerador são registadas com o perfil real do CB antes de executar.

A Pessoa 2 aplica e repõe a configuração, acompanha as métricas de Payment e valida pagamentos/Notification com evidência de Order. O contador inclui retries e diagnósticos diretos; os histogramas Payment e a latência de checkout medem camadas diferentes. Respostas de pedidos em curso podem chegar durante OPEN; a ausência de novas chamadas exige evidência do cliente Order. Métricas agregadas não comprovam sozinhas unicidade de cobrança ou causalidade de Notification.

O cenário está implementado em [k6/circuit-breaker.js](./k6/circuit-breaker.js) e corre na CI. Consultar [execução e resultados](#teste-de-carga-k6-da-parte-ii-circuit-breaker).

## Índice

- [Estado da Parte II — Fase 1](#estado-da-parte-ii--fase-1)
- [Arquitetura](#arquitetura)
- [Estrutura do repositório](#estrutura-do-repositório)
- [Pré-requisitos](#pré-requisitos)
- [Início rápido com Docker Compose](#início-rápido-com-docker-compose)
- [Implementação em Kubernetes](#implementação-em-kubernetes)
- [CI/CD](#cicd)
- [Serviços](#serviços)
  - [Payment: API, modelos e falhas](#payment)
  - [Inventory: stock e reservas](#inventory)
- [Monitorização](#monitorização)
  - [Métricas de Payment](#métricas-de-payment)
- [Testes](#testes)
  - [Testes dos modelos de Payment](#testes-dos-modelos-de-payment)
- [Dados persistentes](#dados-persistentes)
  - [Persistência e concorrência de Payment](#persistência-e-concorrência-de-payment)
- [Desenvolvimento local](#desenvolvimento-local)
  - [Executar Payment localmente](#executar-payment-localmente)
- [Execução isolada de Payment em contentor](#execução-isolada-de-payment-em-contentor)
- [Histórico de validação de Payment](#histórico-de-validação-de-payment)
- [Utilização de IA](#utilização-de-ia)
- [Autores](#autores)

## Arquitetura

Todo o tráfego externo entra pelo **API Gateway**, que comunica de forma síncrona (HTTP) com o Catalog e o Order. O Order e o Notification comunicam de forma assíncrona através do RabbitMQ. Cada serviço acede apenas aos seus próprios dados.

| Componente | Responsabilidade | Tecnologia |
|---|---|---|
| API Gateway | Ponto de entrada, encaminhamento e rate limiting de `POST /orders` | FastAPI, httpx, Redis |
| Catalog | Metadados dos eventos (nome, local, data, preço base) | FastAPI, Pydantic, Faker |
| Order | Criação e consulta de compras; pagamento síncrono com circuit breaker e retry; publicação de `OrderCreated` após pagamento | FastAPI, SQLite, aio-pika |
| Payment | Simulação/persistência de pagamentos (idempotente por `order_id`), falhas dinâmicas e métricas | FastAPI, SQLite, prometheus-client |
| Inventory | Stock de bilhetes, reserva e libertação idempotentes por `order_id` ([Inventory](#inventory)) | FastAPI, SQLite, prometheus-client |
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
├── payment/                # Serviço Payment
├── inventory/              # Serviço Inventory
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

   Com o pagamento aprovado, o Order responde `201 Created` com a compra `CONFIRMED`, e o Notification regista `Notification sent: order_id=<id> status=SENT`.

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

## Desenvolvimento local

Os comandos de cada serviço indicam o diretório de execução. Para Payment, começar na raiz do repositório.

### Executar Payment localmente

Requisitos: Python 3.12 ou 3.13 com `venv` e `pip`, porta local 8004 disponível e diretório gravável para SQLite. Não requer RabbitMQ, Redis ou um servidor de base de dados separado.

No PowerShell, a partir da raiz do repositório:

```powershell
cd payment
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8004 --workers 1
```

Não é necessário ativar o ambiente virtual. Executar o servidor a partir de `payment/` para resolver os imports locais. Usar um único worker, sem `--reload`, conforme a estratégia prevista de coordenação num processo. Encerrar com `Ctrl+C`.

| Endereço | Resultado |
|---|---|
| http://127.0.0.1:8004/ | HTTP 200 e identificação do serviço. |
| http://127.0.0.1:8004/docs | Documentação Swagger UI automática. |
| http://127.0.0.1:8004/openapi.json | Especificação OpenAPI, título `TicketMEI Payment`. |

Resposta de `GET /`:

```json
{
  "message": "TicketMEI Payment Service is running"
}
```

A resposta de identificação confirma apenas disponibilidade HTTP. O arranque também inicializa SQLite; o fluxo POST /payments verifica o processamento e a persistência.

## Execução isolada de Payment em contentor

Pré-requisitos: Docker Desktop com motor Linux ativo e porta 8004 disponível. A partir da raiz do repositório, consultar os recursos existentes antes de criar os nomes do exemplo:

```powershell
docker context show
docker info
docker ps -a --format '{{.Names}}'
docker volume ls
```

Se necessário, iniciar o Docker Desktop com `docker desktop start` e aguardar o motor disponível. A imagem usa Python 3.13-slim, WORKDIR /app e apenas requirements.txt de produção. Os packages são copiados explicitamente; .venv, testes, dados SQLite, ficheiros .env, logs e caches ficam fora do contexto de build.

Construir e executar:

```powershell
docker build -t ticketmei-payment:local ./payment
docker volume create ticketmei-payment-data
docker run -d --name ticketmei-payment-local -p 127.0.0.1:8004:8004 --mount type=volume,source=ticketmei-payment-data,target=/var/lib/payment ticketmei-payment:local
```

Usar um nome diferente se os nomes indicados já pertencerem a outro trabalho; não remover recursos existentes para resolver conflitos. A publicação em 127.0.0.1 serve a verificação administrativa local, sem expor Payment na rede externa. Dentro do contentor, Uvicorn escuta em 0.0.0.0:8004, com um worker e sem reload.

O utilizador/grupo appuser tem UID/GID 10001. O diretório /var/lib/payment é criado com esse proprietário durante o build. PAYMENT_DATABASE_PATH tem por omissão /var/lib/payment/payments.db. O volume nomeado deve preservar todo o diretório, incluindo ficheiros WAL/SHM. Não há VOLUME anónimo no Dockerfile. Volumes existentes precisam de permissões compatíveis; o arranque não executa chown como root nem muda automaticamente dados preexistentes.

Consultar estado, logs e métricas:

```powershell
docker inspect --format '{{.State.Health.Status}}' ticketmei-payment-local
docker logs --tail 50 ticketmei-payment-local
Invoke-WebRequest -Uri http://127.0.0.1:8004/metrics
```

O HEALTHCHECK usa urllib.request da biblioteca padrão para GET /metrics, a cada 10 s, com timeout Docker de 5 s, timeout HTTP de 2 s, período inicial de 20 s e três falhas consecutivas para unhealthy. Não instala curl nem incrementa o contador de pagamentos. Verifica disponibilidade HTTP, não uma nova gravação na base em cada execução.

Recriar o contentor preservando pagamentos no mesmo volume:

```powershell
docker stop --time 30 ticketmei-payment-local
docker rm ticketmei-payment-local
docker run -d --name ticketmei-payment-local -p 127.0.0.1:8004:8004 --mount type=volume,source=ticketmei-payment-data,target=/var/lib/payment ticketmei-payment:local
```

Ao recriar com o mesmo volume, um pagamento bem-sucedido deve ser recuperado com HTTP 200, mesmo UUID e timestamp. Configuração de falhas e métricas voltam a zero no novo processo. Nunca executar duas instâncias/workers simultâneos sobre esta base.

Remover o contentor não elimina o volume nomeado. Para eliminar explicitamente os dados deste exemplo, depois de parar/remover o contentor e confirmar que são apenas dados de teste:

```powershell
docker volume rm ticketmei-payment-data
```

## CI/CD

O workflow [ci.yml](./.github/workflows/ci.yml) corre em cada `push`, `pull_request`.

| Job | Função |
|---|---|
| `compose-and-k6` | Valida o `docker-compose.yml`, constrói as imagens, inicia a stack e corre os testes k6 (Parte I, Circuit Breaker e Saga, cerca de 12 min) |
| `detect-service-changes` | Identifica os serviços alterados (`api-gateway/`, `catalog/`, `order/`, `notification/`) |
| `publish-service-images` | Constrói só as imagens alteradas e publica-as em `ghcr.io/<owner>/ticketmei-<serviço>:sha-<Git SHA>` |
| `update-kubernetes-image-tags` | Atualiza a imagem nos Deployments correspondentes em `k8s/` e faz commit na branch |

Em pull requests, as imagens são construídas mas não publicadas. Uma execução manual (`workflow_dispatch`) constrói e publica as cinco imagens.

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

**Rate limiter.** O endpoint `POST /orders` está limitado a 5 pedidos por janela de 1 segundo por IP de cliente. Um script Lua incrementa o contador no Redis e define o tempo de expiração de forma atómica. Acima do limite, o Gateway responde `429 Too Many Requests` com o cabeçalho `Retry-After`. Se o Redis estiver indisponível, responde `503`.

| Variável | Omissão | Descrição |
|---|---|---|
| `CATALOG_URL` | `http://localhost:8001` | URL do Catalog |
| `ORDER_URL` | `http://localhost:8002` | URL do Order |
| `REDIS_URL` | `redis://redis:6379/0` | URL do Redis |
| `RATE_LIMIT_REQUESTS` | `5` | Pedidos permitidos por janela |
| `RATE_LIMIT_WINDOW_SECONDS` | `1` | Duração da janela, em segundos |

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
- **Kubernetes:** a ConfigMap `catalog-events` monta um conjunto fixo de 100 eventos e, no cluster local, 50 eventos adicionais para k6, partilhado pelas duas réplicas. Para atualizar os dados, aplique a ConfigMap e reinicie o Deployment (montagens com `subPath` não são atualizadas automaticamente).

O código segue uma organização em camadas: `controller/`, `services/`, `repositories/`, `model/`, `factories/`, `seeds/` e `monitoring/`.

| Métrica | Tipo | Labels |
|---|---|---|
| `catalog_requests_total` | Counter | `endpoint`, `http_status` |
| `catalog_request_duration_seconds` | Histogram | `endpoint` |

### Order

| Método | Endpoint | Descrição |
|---|---|---|
| POST | `/orders` | Cria a compra, pede o pagamento ao Payment e, se aprovado, passa a `CONFIRMED`, publica `OrderCreated` e devolve `201 Created` |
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
- A compra é gravada como `PENDING` antes do pagamento. Após o pagamento, o Order grava `CONFIRMED` e o evento `OrderCreated` na mesma transação e devolve `201 Created` com o `order_id`.
- Se o circuito já estiver aberto, o Order grava a compra como `FAILED`, aborta a Saga e devolve `503` com `{"error": "Payment system unavailable, try again later"}` sem reservar bilhetes nem chamar o Payment. Se o circuito abrir entre a reserva e a primeira tentativa de pagamento, o Order liberta a reserva. Se o `release` falhar, a Saga fica em `COMPENSATION_PENDING` e o worker de recuperação repete-o.
- Após uma recusa (`422`) ou falha gravada (`500 FAILED`) sem mais tentativas, o Order pede o cancelamento ao Payment antes de devolver os bilhetes. Com `CANCELLED`, liberta a reserva e devolve `502 FAILED`. Se alguma cobrança já tiver sido concluída, o Payment devolve `SUCCESS` e o Order confirma a compra.
- Se a cobrança ou o cancelamento ficarem por confirmar, a compra permanece `PENDING` e o Order responde `503`. Após `SAGA_RESERVATION_RECOVERY_GRACE_SECONDS`, o worker reconcilia `PAYMENT_UNKNOWN` e `PAYMENT_PENDING` através de `POST /payments/orders/{order_id}/cancel`. Este pedido idempotente bloqueia cobranças tardias em SQLite ou recupera um sucesso anterior. Sem uma decisão válida, a reserva mantém-se para nova tentativa. Uma reserva em `RESERVATION_UNKNOWN` há mais de `SAGA_RESERVATION_GIVE_UP_SECONDS` é libertada antes de iniciar qualquer cobrança.
- O worker da outbox publica `OrderCreated` em `orders.exchange` em lotes de até 32 eventos. Só marca cada publicação após confirmação do RabbitMQ. Se a publicação falhar, o evento fica pendente e o worker volta a tentar sem repetir a reserva ou a cobrança.
- O Order calcula `total_amount = base_price × quantity` em euros com o preço validado de `GET /events/{event_id}`. Cada processo reutiliza esse preço durante cinco segundos. Uma alteração de preço ou indisponibilidade do Catalog pode demorar esse tempo a refletir-se no checkout. Ao consultar o Catalog, um evento inexistente (404), serviço indisponível (503) ou preço inválido (502) interrompe a compra antes da Saga. O stock é sempre validado pelo Inventory.

| Variável | Omissão | Descrição |
|---|---|---|
| `RABBITMQ_URL` | `amqp://guest:guest@rabbitmq:5672/` | Ligação ao RabbitMQ |
| `RABBITMQ_QUEUE` | `order_created` | Fila de publicação |
| `MAX_TICKETS_PER_ORDER` | `10` | Máximo de bilhetes por compra |
| `CATALOG_URL` | `http://localhost:8001` | URL do Catalog (`http://catalog:8001` em Compose e Kubernetes) |
| `ORDER_DATABASE_PATH` | `data/orders.db` | Ficheiro SQLite (`/var/lib/order/orders.db` em Compose e Kubernetes) |
| `PAYMENT_URL` | `http://payment:8004` | Endereço do Payment |
| `PAYMENT_TIMEOUT` | `5.0` | Timeout (s) de cada chamada ao Payment |
| `PAYMENT_MAX_ATTEMPTS` | `3` | Tentativas por pagamento (retry com jitter exponencial) |
| `PAYMENT_RETRY_BASE_DELAY` / `PAYMENT_RETRY_MAX_DELAY` | `0.2` / `2.0` | Base e limite (s) do intervalo aleatório entre tentativas |
| `CB_FAILURE_THRESHOLD` | `3` | Falhas ou respostas lentas consecutivas que abrem o circuito |
| `CB_LATENCY_THRESHOLD` | `5` (`2` em Compose e Kubernetes) | Latência (s) a partir da qual uma resposta conta como falha; tem de ser inferior a `PAYMENT_TIMEOUT` |
| `PAYMENT_MAX_CONCURRENCY` | `8` | Chamadas ao Payment em simultâneo. As restantes esperam uma vaga e essa espera não conta para `CB_LATENCY_THRESHOLD`. Se o circuito abrir durante a espera, a chamada falha logo sem contactar o Payment. Evita que uma rajada (por exemplo, 20 pagamentos ao mesmo tempo na Saga) faça as últimas chamadas parecer lentas e abra o circuito. |
| `STOCK_WAIT_SECONDS` | `30` | Se o Inventory recusar por falta de stock mas existirem outras Sagas do mesmo evento em curso (podem ainda libertar bilhetes na compensação), o Order espera que uma termine (até este limite) e repete a reserva. Só devolve 409 quando nenhuma outra Saga do evento está em curso. |
| `CB_RECOVERY_TIMEOUT` | `15` | Tempo (s) em OPEN antes de passar a HALF-OPEN |
| `SAGA_RECOVERY_INTERVAL_SECONDS` | `10` | Intervalo (s) do worker de recuperação da Saga |
| `SAGA_RESERVATION_RECOVERY_GRACE_SECONDS` | `60` | Carência (s) antes de retomar ou reconciliar uma Saga parada; deve exceder o tempo máximo de uma chamada ao Payment com retries |
| `SAGA_RESERVATION_GIVE_UP_SECONDS` | `300` | Tempo (s) em `RESERVATION_UNKNOWN` a partir do qual se liberta a reserva e se desiste |

O circuito tem os estados CLOSED, OPEN e HALF-OPEN. Em HALF-OPEN só passa um pedido de teste. Se for bem-sucedido e rápido, o circuito fecha. Se falhar ou for lento, o circuito reabre. A verificação antes da reserva não consome essa oportunidade de teste. O circuito é verificado novamente antes de cada tentativa de pagamento.

| Métrica | Tipo | Labels |
|---|---|---|
| `orders_initiated_total` | Counter | `status` |
| `order_requests_total` | Counter | `method`, `endpoint`, `http_status` |
| `order_request_duration_seconds` | Histogram | `endpoint` |
| `circuit_breaker_state` | Gauge | 0 = CLOSED, 1 = OPEN, 2 = HALF-OPEN |
| `circuit_breaker_fallbacks_total` | Counter | pedidos rejeitados pelo circuito |
| `payment_client_requests_total` | Counter | `status` indica o código HTTP, `timeout` ou `network_error` por tentativa de `POST /payments`. Pedidos bloqueados pelo circuito não contam. |

### Payment

Microsserviço Payment em Python/FastAPI, com as etapas 3–12 da Parte II, Fase 1. Processa pagamentos simulados bem-sucedidos, guarda-os em SQLite e coordena pedidos simultâneos por compra e recupera o sucesso original. Aplica a taxa de erros às novas tentativas e preserva o histórico de falhas. Aplica atrasos assíncronos e permite repor a configuração sem reiniciar. Não comunica com Order ou outros serviços.

Os caminhos da tabela seguinte são relativos a `payment/`.

#### Estrutura de Payment

| Ficheiro ou pasta | Responsabilidade |
|---|---|
| `main.py` | Factory create_app, routers e inicialização SQLite no lifespan. |
| `Dockerfile` | Imagem Python 3.13 com utilizador sem privilégios e HEALTHCHECK. |
| `.dockerignore` | Exclui ambiente local, testes, caches e dados do contexto de build. |
| `requirements.txt` | Dependências Python do serviço. |
| `controller/home_controller.py` | Resposta de identificação em `GET /`. |
| `controller/` | Camada HTTP: rotas e tratamento dos pedidos. |
| `model/fault_configuration.py` | Configuração imutável com validação de taxa e atraso. |
| `services/fault_configuration_store.py` | Snapshots e substituição completa em memória. |
| `tests/test_payment_delays.py` | Testes controlados de espera, reposição, cancelamento e concorrência. |
| `tests/test_simulated_errors.py` | Testes determinísticos de probabilidades, respostas FAILED e recuperação. |
| `tests/test_fault_configuration.py` | Testes de validação HTTP, reposição, isolamento e concorrência. |
| `model/payment.py` | Modelos PaymentCreate, PaymentStatus e Payment, com validação e serialização. |
| `tests/test_payment_models.py` | Testes unitários dos modelos e exemplos do contrato. |
| `controller/payments_controller.py` | POST /payments, GET /payments/orders/{order_id} e respostas HTTP. |
| `services/payments_service.py` | Processamento simulado e recuperação de sucesso anterior. |
| `services/order_locks.py` | Locks por compra com contagem de detentores e pedidos à espera. |
| `services/thread_operations.py` | Conclusão das operações em thread antes de propagar cancelamento. |
| `tests/test_payment_concurrency.py` | Testes assíncronos de concorrência, cancelamento e recuperação. |
| `repositories/payments_repository.py` | Ligações, esquema, transações e consultas SQLite. |
| `tests/test_payments.py` | Testes HTTP, persistência e falhas técnicas. |
| `requirements-dev.txt` | Dependências de desenvolvimento, incluindo httpx para TestClient. |
| `monitoring/metrics.py` | Registry, Counter HTTP e Histogram de duração por aplicação. |
| `monitoring/middleware.py` | Instrumentação ASGI de POST /payments por código HTTP. |
| `controller/metrics_controller.py` | Exposição em texto Prometheus em GET /metrics. |
| `tests/test_payment_duration.py` | Duração, buckets, relógio controlado e consistência com Counter. |
| `tests/test_payment_metrics.py` | Contagem, exclusões, concorrência, cancelamentos e isolamento. |

Os ficheiros `__init__.py` identificam os packages Python. A monitorização expõe o Counter HTTP e o histograma de duração.

#### Pagamentos e respostas HTTP

Exemplo PowerShell com o servidor ativo:

```powershell
$paymentRequest = @{ order_id = [guid]::NewGuid().ToString(); amount = "40.00" } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8004/payments -ContentType 'application/json' -Body $paymentRequest
```

Resposta inicial: HTTP 201 e objeto com `id`, `order_id`, `amount`, `status: "SUCCESS"` e `processed_at` UTC. Repetir a mesma variável `$paymentRequest` recupera o mesmo objeto com HTTP 200. Alterar o montante para o mesmo order_id devolve HTTP 409 com `PAYMENT_AMOUNT_CONFLICT`. Um pedido inválido devolve HTTP 422 sem criar associação ou tentativa.

O serviço só devolve sucesso depois de confirmar o commit da tentativa. Erros SQLite/IO devolvem HTTP 500 com `{"detail": "Payment storage unavailable"}`; não representam uma falha simulada de pagamento. A simulação decide SUCCESS/FAILED a partir de error_rate, com atraso assíncrono conforme delay_seconds.

#### Modelos e validação de Payment

| Modelo | Campos |
|---|---|
| `PaymentCreate` | `order_id` UUID e `amount` como string validada. |
| `PaymentStatus` | Enum de strings `SUCCESS` ou `FAILED`. |
| `Payment` | `id`, `order_id`, `amount`, `status` e `processed_at`. |

Todos os campos são obrigatórios, sem valores nulos ou geração automática de identificadores/timestamps. Os modelos rejeitam campos adicionais.

`amount` mantém uma string positiva com duas casas decimais, ponto e dígitos ASCII, como `"40.00"`. O tipo reutilizável `PaymentAmount` aplica a mesma regra ao pedido e ao resultado. A validação usa `Decimal` para verificar positividade, sem float ou arredondamento. Rejeita números JSON, zero, negativos, espaços, quebras de linha, vírgulas, notação exponencial e casas decimais diferentes de duas. Não é imposto um montante máximo.

Identificadores são UUIDs, sem restrição de versão, serializados no formato canónico. `processed_at` aceita strings RFC 3339 com fuso ou objetos datetime com fuso, normaliza para UTC e serializa com `Z`, mantendo microssegundos quando existirem. Rejeita datas sem hora, horas sem fuso e timestamps numéricos.

Exemplo de validação em Python, a partir de `payment/`:

```python
from model.payment import PaymentCreate

request = PaymentCreate.model_validate({
    "order_id": "2eea88a3-0546-4507-bfd8-937410f94975",
    "amount": "40.00",
})
print(request.model_dump_json())
```

Entradas inválidas nos modelos produzem `pydantic.ValidationError`. No endpoint, FastAPI devolve HTTP 422 antes de executar o serviço. Os modelos estão associados a POST /payments e aparecem no OpenAPI.

#### Configuração de falhas de Payment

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

Sem recusas configuradas e com taxa zero, a tentativa tem SUCCESS; na taxa um, FAILED, sem sorteio em ambos os casos. Entre zero e um, usa random.random da biblioteca padrão: falha se o valor sorteado for estritamente inferior a error_rate. É uma probabilidade independente por tentativa, não uma quota garantida numa amostra pequena. Não há seed fixa em produção; o construtor PaymentsService permite injetar random_source para testes determinísticos.

Cada tentativa concluída recebe UUID e timestamp UTC próprios e só é devolvida após commit. As falhas de error_rate devolvem HTTP 500. O parâmetro de consulta opcional `declines=N` configura N recusas definitivas com HTTP 422 e grava FAILED. Consultar o [contrato](docs/payment-api-contract.md). Erro de armazenamento devolve HTTP 500 com detail="Payment storage unavailable", sem apresentar uma tentativa como persistida. O OpenAPI documenta ambos os formatos.

Repetir após FAILED permite outra tentativa, preservando o histórico e o montante associado. Depois de um SUCCESS, repetições devolvem sempre o original com 200, mesmo a 100% de erros. Alterar o montante após falha ou sucesso continua a devolver 409. Atrasos artificiais implementados na etapa 9, conforme descrito abaixo.

Exemplo PowerShell:

```powershell
$faultConfiguration = @{ error_rate = 0.8; delay_seconds = 10 } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8004/payments/configure-faults -ContentType 'application/json' -Body $faultConfiguration
$normalConfiguration = @{ error_rate = 0; delay_seconds = 0 } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8004/payments/configure-faults -ContentType 'application/json' -Body $normalConfiguration
```

##### Atrasos e reposição — etapa 9

Depois de decidir SUCCESS/FAILED pelo snapshot, o serviço aguarda asyncio.sleep(delay_seconds) apenas se o atraso for positivo. A espera aplica-se aos dois resultados. Só depois gera UUID e processed_at UTC, guarda a tentativa e responde após commit. Não mantém ligação/transação SQLite aberta durante a espera; apenas o lock daquela compra. Outras compras e o endpoint de configuração continuam disponíveis.

Repor ambos os campos a zero restaura as próximas tentativas, sem reinício. Uma tentativa em curso mantém a taxa e o atraso originais; a reposição não encurta a sua espera. Pedidos ainda à espera do lock capturam a configuração quando iniciarem o processamento. Um duplicado de um sucesso aguarda o processamento original, recupera-o com 200 e não executa novo atraso.

A espera artificial é cancelável sem shield. Cancelar durante a espera preserva a associação compra–montante, não guarda resultado final, limpa o lock e permite retry com a configuração vigente. Depois de agendada uma operação SQLite, mantém-se a regra de aguardar commit/rollback antes de libertar o lock. Um timeout do cliente não prova cancelamento do handler: se o sucesso for guardado, a repetição recupera-o sem duplicação.

O argumento opcional sleep_source no construtor PaymentsService, depois de random_source, permite injetar uma espera assíncrona para testes; em produção usa asyncio.sleep. Testes usam eventos e AsyncMock, sem patch global de asyncio.sleep ou esperas reais de dez segundos.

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

### Inventory

Guarda o stock de bilhetes por evento (`event_id`, `total_tickets`, `available_tickets`) na sua própria base SQLite. Porta interna 8005. Pedidos, respostas e códigos de erro estão no [contrato HTTP](docs/inventory-api-contract.md).

Em Compose, o Inventory está disponível em `inventory:8005` na rede interna. Em Kubernetes, a NetworkPolicy permite ligações dos pods Order e Prometheus no namespace `ticketmei`. Nos dois ambientes, o Prometheus recolhe `/metrics` a cada 5 segundos. A consulta `up{job=~"inventory|order"}` deve devolver 1 para cada alvo ativo. Em Kubernetes, os alvos são descobertos pelas anotações dos pods.

As métricas `saga_transactions_initiated_total`, `saga_transactions_success_total`, `saga_transactions_aborted_total` e `saga_compensations_executed_total` pertencem ao orquestrador. São recolhidas pelo job `order`, que as expõe em `/metrics`. O checkout executa a Saga: reservar, pagar e confirmar, com compensação (`release`) quando o pagamento falha.

Em Compose e Kubernetes, as regras `saga:transactions_initiated:rate1m`, `saga:transactions_success:rate1m` e `saga:transactions_aborted:rate1m` calculam transações por segundo numa janela de um minuto. `saga:compensations_executed:rate1m` calcula a mesma taxa para tentativas de compensação por `outcome`.

O dashboard **TicketMEI Saga e Inventory**, na pasta **Monitoring** do Grafana, mostra os totais no período selecionado, a percentagem de sucesso entre Sagas terminadas, as tentativas de compensação por resultado e o stock por evento. O painel de latência compara o p95 de Sagas bem-sucedidas e compensadas, da criação ao estado final, incluindo o tempo de recuperação.

O CI publica a imagem `ticketmei-inventory` no GHCR com a etiqueta `sha-<Git SHA>` e atualiza `k8s/inventory/deployment.yaml`. O Argo CD sincroniza o manifesto em `main`. Para o primeiro arranque, o cluster precisa de acesso de leitura ao pacote GHCR e de armazenamento para o PVC de 1 Gi. Com o contexto global selecionado, verificar a imagem, o arranque e o volume:

```sh
kubectl -n ticketmei get deployment inventory -o jsonpath='{.spec.template.spec.containers[0].image}'
kubectl -n ticketmei rollout status deployment/inventory --timeout=180s
kubectl -n ticketmei get pvc inventory-data
```

| Endpoint | Função |
|---|---|
| `POST /inventory/reserve` | Reserva bilhetes para um `order_id` |
| `POST /inventory/release` | Devolve os bilhetes de um `order_id` (compensação da Saga) |
| `GET /inventory/{event_id}` | Consulta o stock de um evento |
| `POST /inventory/stock` | Define o stock quando todos os bilhetes estão disponíveis. Caso contrário, devolve 409 `STOCK_IN_USE` |
| `GET /metrics` | `inventory_requests_total`, `inventory_request_duration_seconds` e `inventory_available_tickets` |

A reserva é uma transação `BEGIN IMMEDIATE` com um `UPDATE` condicional (`WHERE available_tickets >= ?`), por isso não há overbooking com pedidos concorrentes. Um `CHECK` na base garante `0 <= available_tickets <= total_tickets`. Um `release` de um `order_id` desconhecido fica registado, para recusar um `reserve` atrasado.

| Variável | Omissão | Descrição |
|---|---|---|
| `INVENTORY_DATABASE_PATH` | `data/inventory.db` (no contentor, `/var/lib/inventory/inventory.db`) | Ficheiro da base de dados |

#### Executar Inventory localmente

A partir de `inventory/`, em Git Bash:

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements-dev.txt
.venv/Scripts/python.exe -m uvicorn main:app --port 8005
```

#### Carregar o stock

No Compose e em Kubernetes, o Inventory consulta `GET /events` do Catalog no arranque e cria apenas os eventos em falta. Reiniciar preserva o stock existente e as reservas. Se o Catalog estiver indisponível, o Inventory usa os dados persistidos. Sem dados, o arranque falha até o Catalog estar disponível. Para correr fora dos contentores, definir `CATALOG_URL=http://127.0.0.1:8001` antes de iniciar o Inventory.

Por omissão o stock corresponde a `total_tickets`. O CI define `INVENTORY_MIN_TICKETS=20000` para os ensaios de carga em volumes novos. Os comandos abaixo usam Bash. Em PowerShell, definir `$env:INVENTORY_MIN_TICKETS="20000"` antes de executar `docker compose up -d --build --wait` numa sessão de teste. O teste de Saga cria os seus próprios eventos.

O carregamento manual preserva as reservas e as vendas. Se houver bilhetes indisponíveis, o Inventory recusa a reposição mesmo que o pedido repita a capacidade atual. Para repetir um teste com vendas confirmadas, usar um novo evento.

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

### Métricas de Payment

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

#### Duração dos pedidos de Payment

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

### Testes individuais e suites k6

Cada teste define a carga, as verificações e os limiares no respetivo ficheiro. [common.js](./k6/common.js) reúne os endereços e as funções partilhadas. Os testes individuais começam imediatamente.

| Ficheiro | Teste |
|---|---|
| [events.js](./k6/events.js) | Consulta de eventos |
| [orders.js](./k6/orders.js) | Criação e consulta de compras |
| [rate-limit.js](./k6/rate-limit.js) | Limite de pedidos por IP |
| [queue-burst.js](./k6/queue-burst.js) | Rajada de compras para a fila RabbitMQ |
| [circuit-breaker.js](./k6/circuit-breaker.js) | Compras, injeção de falhas e recuperação do Payment |
| [saga.js](./k6/saga.js) | 1 000 compras concorrentes com 20 bilhetes num ambiente de teste |

Para executar um teste individual, indicar o ficheiro no Compose ou no [Job do Kubernetes local](k6/job.yaml). A [Saga](#teste-de-carga-k6-da-fase-2-saga) requer stock novo e ausência de outras compras.

```powershell
docker compose --profile testing run --rm k6 run rate-limit.js
```

[load-test.js](./k6/load-test.js) coordena os horários e as suites usadas pela CI. A variável `SUITE` escolhe o que corre.

| `SUITE` | Cenários | Duração |
|---|---|---|
| `all` (omissão) | Parte I, Saga e Circuit Breaker | cerca de 12 min |
| `part1` | `events`, `orders`, `rate_limit`, `queue_burst` | cerca de 6 min 30 s |
| `resilience` | `cb_orders` e `cb_chaos` (circuit breaker) | cerca de 5 min |
| `saga` | `purchase_burst` (1 000 VUs, sem compras externas) | cerca de 1 min |

Na suite `all`, o k6 verifica primeiro uma compra de referência, prepara o evento da Saga e lança a Saga em paralelo com as consultas de eventos. Aos 215 s verifica as compensações e repõe o Payment. As compras da Parte I começam aos 270 s e o Circuit Breaker aos 400 s. A CI usa este mesmo perfil antes da publicação das imagens.

### Execução no Compose e na CI

Usar uma stack de teste com volumes novos e sem tráfego externo. O ensaio grava compras e configura falhas. Cada execução completa consome os 20 bilhetes do evento 100. Para repetir, utilizar um novo projeto Compose com as portas e nomes de contentores livres.

```powershell
$env:INVENTORY_MIN_TICKETS = "20000"
docker compose up -d --build --wait
docker compose --profile testing run --rm k6 run -e SUITE=all load-test.js
```

Em Bash, definir `export INVENTORY_MIN_TICKETS=20000`. O Compose também aceita `docker compose --profile testing run --rm k6` para a suite completa.

### Teste de carga no Kubernetes local

O [Job](k6/job.yaml) usa os serviços, o Prometheus e o Grafana existentes em `ticketmei`. O Kustomize integrado no kubectl monta os scripts num ConfigMap e adiciona duas NetworkPolicies para permitir ao k6 aceder ao Inventory e ao Payment.

**Antes da primeira execução**, sincronizar `k8s/` pelo Argo CD e aguardar que as duas réplicas do Catalog tenham os eventos de teste. Se a instalação for manual, aplicar a atualização uma vez nos clusters existentes.

```powershell
kubectl --context docker-desktop apply -f k8s/catalog/events-configmap.yaml -f k8s/catalog/deployment.yaml
kubectl --context docker-desktop -n ticketmei rollout status deployment/catalog
```

**Reservar uma janela sem outras compras.** A suite completa configura recusas e atrasos no Payment partilhado. As encomendas, pagamentos e notificações permanecem na aplicação. Se o Job for interrompido durante as falhas, repor o Payment com `POST /payments/configure-faults?declines=0` e o corpo `{"error_rate":0,"delay_seconds":0}` antes de retomar o tráfego.

Na raiz do repositório, executar a suite completa e verificar se o Job termina com `1/1` em `COMPLETIONS`.

```powershell
kubectl --context docker-desktop apply -k k6/
kubectl --context docker-desktop -n ticketmei logs -f job/k6 --pod-running-timeout=240s
kubectl --context docker-desktop -n ticketmei get job k6
```

Após consultar os resultados, remover apenas o Job, o ConfigMap e as duas políticas de teste. Fazer esta limpeza antes de alterar os scripts ou repetir o ensaio, pois aplicar novamente um Job concluído não o reinicia.

```powershell
kubectl --context docker-desktop delete -k k6/
```

Para escolher outra suite, alterar `SUITE=all` nos argumentos de [job.yaml](k6/job.yaml) antes de aplicar. Para um teste individual, substituir `/scripts/load-test.js` por exemplo por `/scripts/rate-limit.js`.

O Job define `LOCAL_TEST_EVENTS=true`. As compras de carga usam os eventos 101–120, com 200 000 bilhetes cada e um mínimo de 20 000 disponíveis no início. A Saga escolhe o primeiro evento `k6 Saga` com os 20 bilhetes livres (121–150). O k6 inicializa apenas stock em falta e preserva as reservas anteriores. Há 30 execuções da Saga por catálogo novo. Quando se esgotarem, acrescentar eventos com nomes `k6 Saga <id>`, IDs novos e 20 bilhetes ao ConfigMap do Catalog e atualizar a anotação `ticketmei/catalog-version` para recarregar os dados.

No período normal e após recuperação, o teste exige mais de 99% de confirmações. Na transição, durante a degradação e na margem de recuperação, aceita também os dois erros 503 previstos pelo Order para circuito aberto e resultado de pagamento incerto. Um 503 com outra mensagem continua a falhar em `orders_unexpected`. Os contadores `orders_insufficient_stock` e `orders_transport_failures` ajudam a distinguir falta de stock e falhas de transporte.

**Validação no Docker Desktop em 15/12/2026.** A suite completa passou todos os limiares com o stock isolado e o Order limitado a 2 CPUs. Após separar o segundo de transição, a repetição de `--suite resilience` registou 13 551 verificações bem-sucedidas a 50 pedidos/s, zero iterações perdidas e zero respostas inesperadas. As 3 000 compras de referência e as 3 001 após recuperação foram confirmadas. Durante os 120 s de degradação, o p95 dos 5 749 fallbacks foi de 89,39 ms. Houve 254 resultados de pagamento incertos, três na transição e 251 na degradação.

### Teste de carga k6 da Fase 2 (Saga)

No Kubernetes local, definir `SUITE=saga` no Job. No Compose, executar o comando seguinte com uma stack nova.

```powershell
docker compose --profile testing run --rm k6 run -e SUITE=saga load-test.js
```

O [teste](./k6/saga.js) usa 20 bilhetes do evento 100 no Compose e na CI ou de um evento dedicado no Kubernetes local e pede ao Payment 980 recusas definitivas através de `POST /payments/configure-faults?declines=980`. O teste usa uma réplica e um processo por serviço. Cada recusa é persistida com estado FAILED e devolve 422 ao Order. O Order executa a compensação e responde 502 ao cliente. O Circuit Breaker e os retries mantêm a configuração normal para falhas técnicas.

Os 1 000 VUs lançam uma compra cada no mesmo segundo diretamente ao Order. O Order admite até `MAX_CHECKOUTS_PER_EVENT` compras em curso por evento e processo (20 por omissão), mantendo a vaga até terminar o checkout. A limitação distribui a carga e permite reutilizar os bilhetes libertados. O Inventory garante a reserva atómica. O perfil é determinístico e mede a compensação sob falhas controladas.

O k6 exige 20 confirmações, 980 compensações e zero rejeições por falta de stock. Verifica cada encomenda, preço e pagamento pelas APIs, o stock final e os contadores de libertações. Compara a duração média das Sagas e o p95 HTTP por resultado. A latência HTTP inclui a espera em fila.

### Teste de carga k6 da Parte II (circuit breaker)

O cenário `cb_orders` de [circuit-breaker.js](./k6/circuit-breaker.js) mantém `RATE` (por omissão 50) `POST /orders` por segundo diretamente no Order. O cenário `cb_chaos` degrada o Payment a meio do teste. O Compose e a CI usam a taxa definida no script e executam `SUITE=all`.

| Fase | Duração | Payment |
|---|---|---|
| `baseline` | 60 s | Normal |
| `transition` | 1 s | Carga contínua. Os pedidos lançados neste segundo podem chegar ao Payment depois de ativada a falha. |
| `degraded` | 120 s | `FAULT_MODE=latency` (10 s de atraso, por omissão) ou `FAULT_MODE=errors` (80% de HTTP 500) |
| `recovery` | 30 s | Reposto; margem para o circuito passar a HALF-OPEN e CLOSED |
| `recovered` | 60 s | Normal |

O teste repõe o Payment no início e no fim, mesmo quando é abortado. Falha se não mantiver a carga (`dropped_iterations`), se as compras não forem confirmadas antes e depois da degradação, se o circuito não abrir, se o fallback não for rápido (p95 < 1 s) ou se surgir uma resposta inesperada.

Para executar só o teste de resiliência, usar volumes de teste com stock suficiente. A variável `INVENTORY_MIN_TICKETS` só se aplica a eventos novos. A injeção de falhas afeta todas as compras da instância do Payment.

Em PowerShell, preparar a stack com o seguinte comando.

```powershell
$env:INVENTORY_MIN_TICKETS = "20000"
docker compose up -d --build --wait
```

Em Bash, preparar a stack da seguinte forma.

```bash
INVENTORY_MIN_TICKETS=20000 docker compose up -d --build --wait
```

Executar o perfil de atraso durante dois minutos com carga constante de 50 pedidos/s. Para testar o perfil alternativo de erros, substituir `latency` por `errors`.

```bash
docker compose --profile testing run --rm k6 run -e SUITE=resilience -e FAULT_MODE=latency load-test.js
```

**Porque a carga vai direta ao Order.** O RNF3 exige um rate limiter por IP no API Gateway, e o k6 envia a partir de um único IP: pelo Gateway, quase todos os 50 pedidos por segundo receberiam `429` e não chegariam ao Order nem ao Payment. O ensaio avalia o circuit breaker entre esses dois serviços, por isso envia `POST /orders` ao Order e o limite do Gateway mantém-se fixo. O rate limiter é validado à parte, no cenário `rate_limit` do `load-test.js`.

Acompanhar as transições do circuito e a latência no dashboard **TicketMEI Metrics**. Os instantes da degradação e da reposição aparecem na saída do k6. As compras criadas ficam nos volumes; para um ensaio isolado, usar outro nome de projeto (`docker compose -p ticketmei-k6 ...`, removido no fim com `down -v`).

Variáveis opcionais para execução direta do k6: `ORDER_URL`, `PAYMENT_URL`, `RATE`, `BASELINE_SECONDS`, `DEGRADED_SECONDS`, `RECOVERY_SECONDS` e `RECOVERED_SECONDS`. No Kubernetes local, usar o [ensaio isolado](#teste-de-carga-no-kubernetes-local) para evitar compras e falhas de pagamento no ambiente normal.

**Validação de 17/12/2026 em Compose local.** O Order usa HTTPX com transporte aiohttp, Uvicorn com as extensões de desempenho e recolha de métricas diretamente no ASGI. Em SQLite WAL, cada operação pode reutilizar uma ligação livre, sem partilhar a transação com outra operação. O ensaio usou a imagem reconstruída do Order, uma rede interna e volumes de teste, sem cAdvisor privilegiado. O perfil `latency` manteve 50 pedidos/s durante 271 s. As 13 551 verificações passaram, sem iterações perdidas, falhas de transporte ou respostas inesperadas.

| Fase | Confirmadas (201) | Circuito indisponível (503) | Pagamento incerto (503) | p95 HTTP |
|---|---:|---:|---:|---:|
| Referência | 3 000 | 0 | 0 | 259,73 ms |
| Transição | 47 | 0 | 3 | 2,85 s |
| Degradação | 0 | 5 988 | 12 | 550,83 ms |
| Recuperação | 1 484 | 16 | 0 | 160,81 ms |
| Após recuperação | 3 001 | 0 | 0 | 312,84 ms |

O Prometheus registou `OPEN` cerca de 6 s após a injeção do atraso de 10 s, tentativas em `HALF_OPEN` durante a degradação e `CLOSED` na primeira recolha após a reposição do Payment. Durante a degradação, a mediana dos fallbacks foi de 3,52 ms e o p95 de 478,21 ms (limite de 1 s). As 247 reservas que exigiram compensação foram libertadas sem falhas. Os restantes pedidos bloqueados antes da reserva não precisaram de compensação.

### Testes de carga (k6)

Os quatro cenários da **Parte I** correm em sequência na CI através de [load-test.js](./k6/load-test.js).

Para executar só os cenários da Parte I com a stack Compose iniciada:

```bash
docker compose --profile testing run --rm k6 run -e SUITE=part1 -e ORDER_URL=http://order:8002 load-test.js
```

Os cenários correm em sequência (cerca de 6 min 30 s no total, abaixo do limite de 7 minutos definido para a demonstração), para que a carga de um não afete as medições do seguinte:

| Cenário | Endpoint | Início | Carga | Thresholds |
|---|---|---|---|---|
| `events` | `GET /events` | 0 s | Rampa até 50 VUs, 4 min (2 min a subir, 1 min 30 s estável, 30 s a descer) | p95 < 10 s; mais de 99% de checks |
| `orders` | `POST /orders` | 4 min 30 s | 1 VU, uma compra a cada 15 s, durante 1 min (4 compras) | p95 < 2 s; `201`, `CONFIRMED`, `order_id` e valores devolvidos |
| `rate_limit` | `POST /orders` | 5 min 40 s | 6 pedidos em paralelo e mais 1 após 1,1 s | Cinco `422` e um `429` na rajada, depois `422` |
| `queue_burst` | `POST /orders` **direto no Order** | 5 min 55 s | 20 compras/s durante 30 s (600 compras) | Mais de 95% de respostas `201` `CONFIRMED` |

O cenário `rate_limit` usa pedidos inválidos (`quantity: 0`). Os pedidos dentro do limite são rejeitados pelo Order com `422`, e o excedente pelo Gateway com `429`. Assim, o teste não cria compras.

O cenário `queue_burst` serve para demonstrar o painel **Mensagens na fila order_created**. Em funcionamento normal a fila está sempre perto de 0: o Notification processa cerca de 10 mensagens/s (100 ms cada) e o rate limiter só deixa passar 5 compras por segundo por IP pelo Gateway. Por isso, este cenário envia as compras diretamente ao Order, a cerca de 20/s. A fila sobe durante os 30 s da rajada e esvazia cerca de 30 s depois. O cenário só corre quando `ORDER_URL` está definido; o serviço `k6` do Compose define `ORDER_URL=http://order:8002`.

Para correr o k6 contra o cluster, defina `BASE_URL`. Para incluir o `queue_burst`, abra primeiro um port-forward para o Order num terminal à parte (o `--address 0.0.0.0` permite ao contentor do k6 alcançá-lo) e defina também `ORDER_URL`:

```powershell
kubectl port-forward --address 0.0.0.0 -n ticketmei svc/order 8002:8002
```

PowerShell:

```powershell
docker run --rm -v "${PWD}/k6:/scripts:ro" -e SUITE=part1 -e BASE_URL=http://host.docker.internal:30080 -e ORDER_URL=http://host.docker.internal:8002 grafana/k6:0.54.0 run /scripts/load-test.js
```

Bash:

```bash
docker run --rm -v "$PWD/k6:/scripts:ro" -e SUITE=part1 -e BASE_URL=http://host.docker.internal:30080 -e ORDER_URL=http://host.docker.internal:8002 grafana/k6:0.54.0 run /scripts/load-test.js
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
python -m pip install -r requirements-dev.txt
PYTHONPATH=. python -m pytest tests -v
cd ..
```

Payment e Notification usam unittest e ambientes separados. A partir da raiz, em PowerShell, executar cada suite num processo próprio:

```powershell
Push-Location payment
try {
    python -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
    .\.venv\Scripts\python.exe -m unittest discover -s tests -v
} finally {
    Pop-Location
}
```

```powershell
Push-Location notification
try {
    python -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt
    .\.venv\Scripts\python.exe -m unittest discover -s tests -v
} finally {
    Pop-Location
}
```

Se o ambiente já existir, reutilizá-lo e omitir a criação. As suites locais não precisam de RabbitMQ, Order ou Payment externos: Notification usa mocks e Payment usa dados temporários. Não juntar as suites num único processo devido aos nomes de packages partilhados. Os logs dos casos de falha simulados são esperados. As validações anteriores aprovaram 99 testes de Payment e 15 de Notification; isso não representa um teste de carga ou validação end-to-end.

Inventory usa o seu próprio ambiente (`requirements-dev.txt`). A partir de `inventory/`:

```bash
.venv/Scripts/python.exe -m unittest discover -s tests -v
```

Os 45 testes cobrem stock, reserva, libertação, idempotência, concorrência (50 pedidos para 20 bilhetes), métricas e inicialização automática. Correm em processo, sem servidor nem serviços externos.

### Testes dos modelos de Payment

A partir de `payment/`, executar com a biblioteca padrão `unittest`, sem instalar dependências adicionais:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_payment_models.py" -v
```

Os testes cobrem dados válidos/inválidos, tipos estritos do montante, campos obrigatórios/adicionais, UUIDs, estados, timestamps, conversão UTC, serialização e exemplos do contrato HTTP.

A suite completa usa o comando da secção anterior, com requirements-dev.txt. Os comandos deste bloco são executados em payment/, usando as dependências já instaladas no ambiente do serviço.

## Dados persistentes

| Componente | Dados | Kubernetes | Docker Compose |
|---|---|---|---|
| Payment | Pagamentos (SQLite), incluindo WAL/SHM em /var/lib/payment | PVC ainda por integrar | Volume na stack ainda por integrar; volume nomeado validado isoladamente |
| Order | Compras (SQLite) | PVC `order-data` (1 GiB) | Volume `order-data` |
| Inventory | Stock e reservas (SQLite), em /var/lib/inventory | PVC `inventory-data` (1 Gi) | Volume `inventory-data` |
| RabbitMQ | Estado do broker e mensagens duráveis | PVC `data-rabbitmq-0` (1 GiB), retido se o StatefulSet for removido | Volume `rabbitmq-data` |
| Prometheus | Séries temporais (7 dias no Kubernetes) | PVC `prometheus-data` (2 GiB) | Volume `prometheus-data` |
| Grafana | Utilizadores e estado | PVC `grafana-data` (1 GiB) | Volume `grafana-data` |

Identidade do contentor: UID/GID 10001; requisitos de volumes e permissões na secção [Execução isolada de Payment em contentor](#execução-isolada-de-payment-em-contentor) e na [checklist de infraestrutura](docs/payment-infrastructure-validation.md).

O Gateway não guarda estado. O Redis guarda apenas contadores temporários, sem persistência em disco. O Catalog lê os eventos de um ficheiro, e o Notification não guarda dados de negócio.

### Persistência e concorrência de Payment

`PAYMENT_DATABASE_PATH` define o ficheiro, por omissão `data/payments.db` relativo ao diretório de trabalho. Em contentor está previsto `/var/lib/payment/payments.db`. A factory `create_app(database_path=...)` permite indicar um caminho explícito, que prevalece sobre a variável. Caminhos vazios e `:memory:` são rejeitados no arranque.

O diretório e o esquema são criados no lifespan, sem efeitos de escrita ao importar a aplicação. O arranque falha se a base não puder ser inicializada; não existe fallback para memória.

SQLite usa WAL, synchronous=NORMAL (um crash do sistema operativo pode perder as últimas transações; a idempotência por order_id protege o retry), foreign_keys=ON e timeout de cinco segundos. Operações de base de dados executam em threads com ligações locais e transações curtas. `payment_orders` fixa o montante por compra; `payment_attempts` guarda tentativas concluídas, com índice que permite apenas um SUCCESS por compra. Não há limpeza automática. O diretório local `payment/data/` está ignorado pelo Git.

Sucessos são recuperáveis após reinício usando o mesmo ficheiro. Preservar todo o diretório da base, incluindo ficheiros WAL auxiliares; não copiar apenas o .db de uma base ativa. Volumes e infraestrutura serão integrados com a Pessoa 3.

**Coordenação da etapa 6:** um asyncio.Lock por order_id protege o processamento inteiro. Pedidos repetidos aguardam sem novo timeout interno e consultam novamente o resultado: primeiro sucesso 201, restantes 200 com o mesmo objeto. Montante diferente continua a devolver 409. Compras diferentes usam locks independentes. O registo conta detentores e pedidos à espera, removendo a entrada quando não há referências. Alterações do registo não têm await e são indivisíveis no mesmo event loop.

Operações SQLite agendadas em threads são acompanhadas por tarefas protegidas com shield. Se o pedido for cancelado, o lock permanece adquirido até a operação terminar, mesmo com cancelamentos repetidos; só depois é propagado CancelledError, sem executar os passos seguintes. Erros durante esse cancelamento são recolhidos e registados. O índice de sucesso único permanece como proteção adicional.

Um timeout/desligamento do cliente não prova falha nem implica necessariamente cancelamento do handler. Repetir o mesmo order_id recupera o sucesso persistido. A garantia limita-se a uma réplica, um processo e o mesmo ficheiro persistente; não se estende a vários workers ou fornecedores reais de pagamentos.

## Histórico de validação de Payment

Resultados registados nas etapas anteriores; a migração documental não voltou a executar estes testes. As contagens são cumulativas em cada etapa e as medições locais não são garantias de desempenho.

**Origem: Testes dos modelos.**

Validação da etapa 5: 29 testes aprovados (14 de modelos e 15 de HTTP/persistência), usando ficheiros temporários. Verificação adicional com Uvicorn real confirmou 201/200/409/422 e recuperação do mesmo pagamento após reiniciar o processo. A versão instalada de Starlette emite um aviso de depreciação do adaptador httpx do TestClient; os testes passam e a dependência está limitada ao desenvolvimento.

**Origem: Configuração dinâmica de falhas e atrasos.**

Validação da etapa 7: 51 testes aprovados (40 anteriores + 11 novos). Verificados validação, NaN/Infinity, imutabilidade, reposição, isolamento, reinicialização do estado, atualizações concorrentes, ausência de escrita SQLite e pagamentos preservados. Uvicorn real confirmou substituição/reposição 200, erros 422 e pagamentos ainda sem falhas/atrasos. O processo temporário foi encerrado.

**Origem: Configuração dinâmica de falhas e atrasos.**

Validação da etapa 8: 63 testes aprovados (51 anteriores + 12 novos), incluindo limites de probabilidade, histórico FAILED, conflito após falha, recuperação de sucesso sem sorteio, erro ao guardar FAILED, snapshot fixo durante gravação, concorrência e OpenAPI. Uvicorn real confirmou 100% → 500/FAILED, reposição zero → 201/SUCCESS para a mesma compra, regresso a 100% → 200 original, conflito 409 e histórico com FAILED/SUCCESS. Processo temporário encerrado.

**Origem: Configuração dinâmica de falhas e atrasos.**

Validação da etapa 9: 75 testes aprovados (63 anteriores + 12 novos). Verificados atrasos zero/positivo/fracionário, SUCCESS/FAILED, timestamp após espera, cancelamento, reposição durante tentativa, compras independentes, configuração responsiva e ausência de transação durante a espera. Uvicorn real: SUCCESS com atraso 10 s demorou 10,047 s; após reposição zero, nova compra 0,031 s; sucesso recuperado com taxa 100% e atraso 10 s configurados 0,032 s; FAILED com atraso 0,2 s demorou 0,250 s. São medições locais, não garantias de latência. O servidor temporário foi encerrado e a base temporária removida.

**Origem: Métricas HTTP — etapa 10.**

Validação: 89 testes aprovados (75 anteriores + 14 novos). Incluem cada status, duplicados, erros técnicos/simulados, cancelamentos antes/depois de início, erro inesperado, exclusões, redirecionamento, concorrência, scraping durante atraso e isolamento. Uvicorn real confirmou os códigos 200/201/409/422/500 com um incremento em cada série, Content-Type correto e scraping/configuração sem alteração do contador. Processo temporário encerrado e base temporária removida.

**Origem: Duração dos pedidos — etapa 11.**

Validação da etapa 11: 99 testes aprovados (89 anteriores + 10 novos), com relógio controlado e sem esperas reais longas na suite. Cobrem buckets/labels, soma/contagem, códigos HTTP, exclusões, erro técnico/inesperado, concorrência, atraso artificial, espera por lock, scraping durante espera, isolamento e cancelamentos. Uvicorn real com atraso 0,2 s observou SUCCESS em 0,219774 s e FAILED em 0,222743 s; _count=2 e _sum=0,442517 s, alinhados com o Counter e com buckets cumulativos. Reposição e scraping não alteraram as observações. São medições locais, não garantias de latência. Servidor temporário encerrado e base temporária removida.

**Origem: Executar em contentor — etapa 12.**

Validação concluída em 18/11/2026: imagem ticketmei-payment:local construída após o utilizador desligar o Kubernetes que esgotava a memória. Os 99 testes locais passaram. No contentor: Python 3.13.18, UID/GID 10001, volume novo gravável sem correção manual, HEALTHCHECK healthy e endpoints disponíveis. Imagem sem .venv, testes, dados locais ou httpx de desenvolvimento. Confirmados 201/200/409/422, falha simulada 500 e recuperação após reposição. Um atraso de 1 s demorou 1,031 s mantendo configuração e scraping responsivos. Counter e Histogram registaram sete pedidos. Após remover e recriar o contentor no mesmo volume, recuperou o pagamento original com 200; métricas e configuração reiniciaram a zero. Contentores e volume temporários removidos, imagem local mantida. A etapa 12 está concluída; integração em Compose/Kubernetes e publicação ainda não foram realizadas.

**Origem: Próximas etapas.**

Validação da etapa 6: 40 testes aprovados (os 29 anteriores e 11 de concorrência/cancelamento). Os testes usam eventos para controlar a ordem, incluindo cancelamentos repetidos durante gravação, limpeza de locks, compras independentes e um histórico FAILED preparado diretamente na base. Uvicorn real confirmou 20 pedidos simultâneos: um 201, dezanove 200, corpos idênticos e uma única tentativa guardada; conflito 409 e recuperação após reinício também confirmados. Os processos temporários foram encerrados.

## Utilização de IA

O enunciado permite a utilização de ferramentas de IA, desde que identificadas.

OpenAI Codex apoiou o diagnóstico e a otimização do Order para 50 pedidos/s, os testes de regressão, a validação local com k6 e Prometheus e a documentação dos resultados de 17/12/2026.

| Ferramenta | Utilização |
|---|---|
| OpenAI Codex | Apoio ao desenvolvimento e à validação de Catalog, Notification e Payment (API, SQLite, idempotência, falhas, métricas, testes e contentor), aos manifestos anteriores e à preparação documental das integrações e do teste de carga. O apoio incluiu a correção da cobrança tardia após compensação da Saga, os testes e a documentação. O novo ensaio k6 não foi executado.
| GitHub Copilot | Coautor dos commits automáticos de atualização das imagens em `k8s/` |
| Claude Code | Análise da conformidade com o enunciado, importação do dashboard RabbitMQ-Overview, desenvolvimento dos testes k6 e documentação; desenvolvimento do serviço Inventory (contrato HTTP, código, testes, Dockerfile, script de carregamento de stock e documentação); endpoint de consulta `GET /payments/orders/{order_id}` do Payment, tratamento do circuito aberto e das falhas definitivas na Saga, e reconciliação de pagamentos desconhecidos e reservas paradas |

Na correção da intermitência do teste k6 da Saga (17/12), o Claude Code apoiou o diagnóstico com logs e medições, a serialização das escritas SQLite no Payment (`payments_repository.py`), a espera por stock em Sagas concorrentes no Order e o ajuste do instante de leitura do teste `k6/saga.js`; os testes unitários e as 5 execuções do k6 foram executados localmente.

OpenAI Codex apoiou a criação da estrutura FastAPI, modelos, validações, endpoint, persistência SQLite, testes, documentação e verificações locais das etapas 3–12. Também apoiou os roteiros das etapas 13.1–16.1 e a atualização dos READMEs; não executou o ensaio de carga nesta preparação.

## Autores

| Nome | Número |
|---|---|
| Guilherme Pedro | 2124623 |
| Jorge Jesus | 2120022 |
| Leonardo Ferreira | 2122422 |
