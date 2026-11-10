# Projeto_SD

Projeto de Sistemas Distribuídos — TicketMEI, plataforma de venda de bilhetes para eventos.

## Stack Docker Compose

Com Docker Desktop iniciado no modo de contentores Linux, criar um ficheiro
`.env` na raiz com `RABBITMQ_USER` e `RABBITMQ_PASSWORD`, usando as credenciais
locais do broker. O Compose lê esse ficheiro automaticamente; não o versionar.
Se já existir um volume RabbitMQ inicializado, manter as credenciais desse broker:
alterar apenas o `.env` não altera os utilizadores existentes.

Na raiz do repositório, iniciar os serviços:

```bash
docker compose config --quiet
docker compose up -d --build --wait
docker compose ps
```

O Gateway encaminha `GET /events` para o Catalog e pedidos de compra para o
Order através da rede interna do Compose. Order publica na fila `order_created`,
consumida pelo Notification. Prometheus recolhe métricas dos serviços, do
RabbitMQ e dos contentores (cAdvisor) a cada cinco segundos.
O Redis fornece o rate limiter partilhado pelo Gateway, configurado para limitar
`POST /orders` a cinco pedidos por janela de 60 segundos por IP. O Grafana
provisiona automaticamente a datasource Prometheus e o dashboard.

| Serviço | Endereço local |
|---|---|
| API Gateway | <http://localhost:8000> |
| Eventos (via Gateway) | <http://localhost:8000/events> |
| Métricas do Gateway | <http://localhost:8000/metrics> |
| Catalog | <http://localhost:8001> |
| Métricas do Catalog | <http://localhost:8001/metrics> |
| Order | <http://localhost:8002> |
| Métricas do Order | <http://localhost:8002/metrics> |
| Notification | <http://localhost:8003/metrics> |
| RabbitMQ Management | <http://localhost:15672> |
| Métricas do RabbitMQ (fila) | <http://localhost:15692/metrics/detailed?family=queue_coarse_metrics&family=queue_consumer_count&family=queue_metrics&vhost=%2F> |
| cAdvisor | <http://localhost:8080> |
| Prometheus | <http://localhost:9090> |
| Prometheus — estado dos targets | <http://localhost:9090/targets> |
| Grafana | <http://localhost:3000> |

Para parar os serviços sem apagar os dados persistentes, executar
`docker compose down`.
Os dados do RabbitMQ, Order, Prometheus e Grafana ficam em volumes nomeados;
`docker compose down -v` remove esses volumes e apaga esses dados.

### Monitorização

| Job Prometheus | Target | Origem das métricas |
|---|---|---|
| `api-gateway`, `catalog`, `order`, `notification` | `<serviço>:<porta>/metrics` | Métricas dos microsserviços |
| `rabbitmq` | `rabbitmq:15692/metrics/detailed` | Métricas detalhadas da fila `order_created` |
| `cadvisor` | `cadvisor:8080/metrics` | CPU, memória, rede e disco de cada contentor |
| `prometheus` | `prometheus:9090/metrics` | Métricas do próprio Prometheus |

Na pasta **Monitoring** do Grafana é provisionado o dashboard
**TicketMEI Metrics**
([ticketmei.json](./grafana/provisioning/dashboards/ticketmei.json)). Mostra o
RPS, a latência p95/p99 e a taxa de erros HTTP 4xx/5xx do Gateway, do Catalog e
do Order. Mostra também as compras iniciadas por estado, as notificações
processadas por estado, a duração do processamento das notificações e as
mensagens na fila `order_created` (total, prontas e não confirmadas).

### CI e testes k6

O workflow [ci.yml](./.github/workflows/ci.yml) é executado em `push`,
`pull_request` e manualmente. Valida a configuração, constrói as imagens,
inicia a stack e executa os testes k6 em [k6/load-test.js](./k6/load-test.js).
Também identifica alterações em `api-gateway/`, `catalog/`, `order/` e
`notification/` e constrói apenas as imagens dos serviços afetados. Em `push`,
publica-as em `ghcr.io/` com a tag `sha-<Git SHA completo>` usando
`GITHUB_TOKEN`; em pull requests, apenas constrói as imagens, sem publicar.
Uma execução manual constrói as quatro imagens, também sem publicar. O workflow
requer que o repositório permita escrita de packages para GitHub Actions.
Depois de publicar com sucesso, atualiza apenas os Deployments dos serviços
alterados em `k8s/` para a imagem `ghcr.io/<owner>/<imagem>:sha-<Git SHA>` e
faz commit dessa alteração na branch do `push`.

O serviço `k6` segue o Compose fornecido pela docente. Usa o profile `testing`,
monta a pasta `k6/` em `/ci-scripts`, que é também a pasta de trabalho, e corre
por omissão `run load-test.js`. Com a stack já iniciada e as credenciais do
RabbitMQ definidas no `.env`:

```bash
docker compose --profile testing run --rm k6
```

O ficheiro tem três cenários k6, executados em sequência, para que a carga de
um não afete as medições do outro.

| Cenário | Endpoint (via Gateway) | Início | Carga | Validações (thresholds) |
|---|---|---|---|---|
| `events` | `GET /events` | 0 s | Até 50 VUs durante 5 min 30 s | p95 < 10 s, mais de 99% de respostas 200 |
| `orders` | `POST /orders` | 6 min | 1 VU, uma compra a cada 15 s, durante 1 min 45 s | p95 < 2 s nas compras válidas, mais de 99% de checks válidos |
| `rate_limit` | `POST /orders` | 8 min | Burst de 6 pedidos simultâneos | Pelo menos uma resposta 429 e todas as respostas 422 ou 429 |

O cenário `orders` envia compras válidas: evento aleatório de 1 a 20, 1 a 4 bilhetes e um email único em `@ticketmei.pt`. O intervalo entre compras mantém o tráfego abaixo do limite de cinco pedidos por 60 segundos.
Em cada compra válida verifica:

- a resposta **202**;
- o estado `PENDING`;
- a presença de `order_id`;
- a correspondência entre `event_id` e `quantity` e os valores enviados.

O cenário `rate_limit` envia seis pedidos inválidos em paralelo; cinco devem
ser rejeitados pela validação do Order com 422, e o excesso pelo rate limiter
com 429. A callback do k6 considera ambos os códigos esperados, para que a
verificação do limite não seja contabilizada como falha HTTP.

## Catalog — Fase 1

O Catalog disponibiliza os metadados estáticos dos eventos e as métricas do serviço. É uma aplicação FastAPI independente do API Gateway, com execução na porta **8001**.

### Tecnologias e organização

- Python 3.13 na imagem Docker, FastAPI e Uvicorn.
- Pydantic para validação dos eventos.
- Faker para geração dos dados no arranque, quando necessário.
- `prometheus-client` para exposição das métricas.

O código segue MVC adaptado a uma API JSON, com camadas complementares:

```text
catalog/
├── main.py                     # Inicialização e composição da aplicação
├── controller/                 # Endpoints de eventos e métricas
├── services/                   # Operações de consulta
├── repositories/               # Leitura, validação e índice por ID
├── model/                      # Modelo Pydantic Event
├── factories/                  # Criação de eventos personalizados ou fictícios
├── seeds/                      # Validação do ficheiro e geração dos dados
├── monitoring/                 # Contador, histograma e middleware
├── data/
│   ├── venue_types.json        # Tipos de espaços usados pela factory
│   └── events.json             # Gerado automaticamente; ignorado pelo Git
├── requirements.txt
├── Dockerfile
├── .dockerignore
└── compose.yaml                # Execução isolada do Catalog
```

### Executar apenas o Catalog

É necessário ter Docker Desktop iniciado, com o motor Linux disponível, e Docker Compose. Não é necessário instalar as dependências Python no Windows para esta modalidade.

Executar os comandos seguintes **na raiz do repositório**:

```bash
docker compose -f catalog/compose.yaml config --quiet
docker compose -f catalog/compose.yaml up -d --build
docker compose -f catalog/compose.yaml ps
docker compose -f catalog/compose.yaml logs -f catalog
```

O arranque está concluído quando os logs apresentam `Application startup complete.`. Para sair do acompanhamento dos logs, usar `Ctrl+C`; o serviço continua em execução.

| Elemento | Valor |
|---|---|
| Serviço Compose | `catalog` |
| Imagem | `ticketmei-catalog:local` |
| Contentor | `ticketmei-catalog` |
| Endereço local | `http://localhost:8001` |
| Documentação Swagger | `http://localhost:8001/docs` |

Para parar e remover o contentor e a rede deste Compose:

```bash
docker compose -f catalog/compose.yaml down
```

O Compose atual não configura volumes: os eventos mantêm-se ao reiniciar o mesmo contentor, mas perdem-se quando este é removido ou substituído. Um novo contentor gera os seus próprios dados.

### Endpoints e testes manuais

| Método | Endpoint | Resposta esperada |
|---|---|---|
| GET | `/events` | 200 com um array de eventos |
| GET | `/events/{event_id}` | 200 com o evento, ou 404 se não existir |
| GET | `/metrics` | 200 com texto em formato Prometheus |
| GET | `/docs` | Documentação interativa da API |

O identificador deve ser um inteiro positivo; valores inválidos devolvem 422.

No Windows, podem ser usados estes comandos em outro terminal:

```bash
curl.exe -i http://localhost:8001/events
curl.exe -i http://localhost:8001/events/1
curl.exe -i http://localhost:8001/events/999999
curl.exe -i http://localhost:8001/events/0
curl.exe http://localhost:8001/metrics
```

Nos dados gerados, o ID 1 existe. O pedido ao ID 999999 devolve 404 se esse identificador não existir no ficheiro.

### Modelo e geração dos eventos

Cada evento contém `id`, `name`, `venue_type`, `venue`, `description`, `city`, `date`, `base_price` e `total_tickets`.

- `id` e `total_tickets` são inteiros positivos.
- `date` inclui fuso horário.
- `base_price` é um Decimal não negativo, com até duas casas decimais, serializado como string no JSON.
- `total_tickets` representa a quantidade estática colocada à venda; o Catalog não implementa reservas nem atualização de stock.

Antes de aceitar pedidos, o Catalog executa o seeder:

1. Preserva `data/events.json` se contiver pelo menos **20 eventos**, todos válidos segundo o modelo e com IDs únicos.
2. Se estiver ausente, vazio, com JSON inválido, eventos inválidos, IDs duplicados ou abaixo do mínimo, gera um novo conjunto de **100 eventos**. O conjunto anterior é substituído, não completado incrementalmente.
3. Prepara os dados num ficheiro temporário e substitui o destino após a escrita.
4. O repository carrega os eventos em memória e cria um índice por ID. Alterações posteriores ao JSON só são lidas após recriar o repository, normalmente reiniciando o serviço.

Os valores 100 e 20 estão atualmente definidos em `catalog/main.py`; não são variáveis de ambiente. O ficheiro gerado é excluído do Git e do contexto Docker, mas `venue_types.json` é incluído na imagem.

### Desenvolvimento local e seeder manual

Os comandos seguintes destinam-se ao **Git Bash no Windows**, a partir da raiz. Python 3.12 foi usado no desenvolvimento local; a imagem Docker usa 3.13.

```bash
# Apenas se ainda não existir um ambiente virtual:
py -3.12 -m venv .venv

./.venv/Scripts/python.exe -m pip install -r catalog/requirements.txt
./.venv/Scripts/python.exe -m uvicorn main:app --app-dir catalog --reload --host 127.0.0.1 --port 8001
```

Usar apenas uma execução na porta 8001 de cada vez: local ou Docker.

Para executar o seeder manualmente no ambiente local:

```bash
cd catalog
../.venv/Scripts/python.exe -m seeds.events_seeder --count 100 --min-count 20 --seed 42 --reference-date "2026-10-25T00:00:00+00:00"
cd ..
```

`--count` define a quantidade a gerar e `--min-count` o mínimo para preservar o ficheiro. Estes argumentos não forçam regeneração quando os dados existentes são válidos. Para repetir os dados gerados, devem manter-se a seed, a referência temporal, o código e a versão do Faker. A execução local altera apenas o JSON local, não o de um contentor já em execução.

### Métricas e integração

| Métrica | Tipo | Labels |
|---|---|---|
| `catalog_requests_total` | Counter | `endpoint`, `http_status` |
| `catalog_request_duration_seconds` | Histogram | `endpoint` |

O middleware mede pedidos bem-sucedidos e erros. O endpoint de detalhe usa a label `/events/{event_id}`, agrupando todos os IDs. O histograma expõe séries `_bucket`, `_sum` e `_count`, úteis para calcular latência e percentis no Prometheus. Os contadores reiniciam com o processo.

## Order — Fase 2

### Endpoints e configuração

| Método | Endpoint | Resposta |
|---|---|---|
| POST | `/orders` | **202 Accepted** com a compra no estado `PENDING`; 422 se o pedido for inválido; 503 se não for possível publicar no RabbitMQ |
| GET | `/orders/{order_id}` | 200 com a compra, ou 404 se não existir |
| GET | `/metrics` | Métricas em formato Prometheus |

Após registar a compra, o Order publica `OrderCreated` na fila definida por
`RABBITMQ_QUEUE`, por omissão `order_created`.

### Métricas HTTP

O serviço Order expõe as métricas HTTP seguintes em `/metrics`:

| Métrica | Tipo | Labels |
|---|---|---|
| `order_requests_total` | Counter | `method`, `endpoint`, `http_status` |
| `order_request_duration_seconds` | Histogram | `endpoint` |

O middleware regista pedidos bem-sucedidos e erros. As rotas são agrupadas pelo
template da rota, e pedidos sem rota correspondente usam a label `unmatched`.
O dashboard **TicketMEI Metrics** apresenta o RPS, p95, p99 e a proporção de
respostas HTTP 4xx/5xx do Order, além do Gateway e Catalog.

## Notification — Fase 2

O Notification consome mensagens `OrderCreated` do RabbitMQ, simula o envio de um email durante **100 ms** e regista o resultado nos logs. Executa como aplicação FastAPI independente na porta **8003**, com um consumidor assíncrono gerido pelo `lifespan` da aplicação. Não envia emails reais nem utiliza uma base de dados.

### Tecnologias e organização

- FastAPI e Uvicorn para o endpoint HTTP.
- `aio-pika` para comunicação assíncrona com RabbitMQ.
- Pydantic para validar as mensagens recebidas.
- `prometheus-client` para as métricas de processamento.
- `asyncio` e `logging`, da biblioteca padrão Python, para simulação e logs.

```text
notification/
├── main.py                     # Arranque e encerramento do consumidor
├── config.py                   # Configuração por variáveis de ambiente
├── controller/                 # Endpoint de métricas
├── consumers/                  # Ligação RabbitMQ e processamento das mensagens
├── model/                      # Modelo Pydantic OrderCreated
├── services/                   # Simulação de envio, logs e instrumentação
├── monitoring/                 # Counter e Histogram
├── tests/                      # Scripts de validação local sem RabbitMQ
├── requirements.txt
├── Dockerfile
├── .dockerignore
└── compose.yaml                # Template isolado; usar o Compose da raiz para integração
```

### Contrato da mensagem e processamento

O Order publica o seguinte contrato, consumido pelo Notification e validado no
fluxo integrado:

```json
{
  "type": "OrderCreated",
  "order_id": "123",
  "email": "cliente@example.com"
}
```

`type` deve ser exatamente `OrderCreated`; `order_id` e `email` devem ser strings
não vazias. O Order envia o UUID da compra como string e o email recebido no
pedido de criação. O modelo do consumidor não valida o formato do email nem
rejeita strings compostas apenas por espaços; o Order valida o email na entrada.

1. O consumidor valida o JSON recebido com o modelo `OrderCreated`.
2. O serviço simula o envio com `await asyncio.sleep(0.1)`.
3. Em sucesso, regista `order_id` e `status=SENT` nos logs e incrementa o contador correspondente.
4. Em falha de processamento, regista a exceção e `status=FAILED`, incrementa o contador e propaga o erro ao consumidor.
5. O consumidor confirma o sucesso com `ack()`; mensagens inválidas ou falhas de processamento são rejeitadas com `reject(requeue=False)`.

Não há repetição automática dessas mensagens rejeitadas. Sem configuração de
encaminhamento para uma fila de mensagens rejeitadas (dead-letter), são
descartadas. Não existe deduplicação de mensagens atualmente. Retry e dead-letter
são decisões adicionais a alinhar com o grupo; o teste de sucesso não valida esses
cenários de falha com um broker real.

### Configuração e desenvolvimento local

| Variável | Valor por omissão | Finalidade |
|---|---|---|
| `RABBITMQ_URL` | Sem valor; obrigatória | URL AMQP com credenciais, endereço, porta e virtual host |
| `RABBITMQ_QUEUE` | `order_created` | Nome da fila consumida |

As variáveis são lidas do ambiente no arranque; a execução local direta não carrega
ficheiros `.env` automaticamente. O consumidor declara a fila com `durable=True`
e usa `prefetch_count=1`. O nome e as propriedades da fila devem coincidir com os
definidos na infraestrutura RabbitMQ.

Comandos para **Git Bash no Windows, na raiz do repositório**, usando o ambiente virtual descrito na secção Catalog:

```bash
./.venv/Scripts/python.exe -m pip install -r notification/requirements.txt

# Definir RABBITMQ_URL no ambiente com as credenciais locais e o broker em localhost.
export RABBITMQ_QUEUE='order_created'

./.venv/Scripts/python.exe -m uvicorn main:app --app-dir notification --reload --host 127.0.0.1 --port 8003
```

Para execução local, `localhost:5672` pressupõe RabbitMQ acessível no PC nessa porta. A ligação é aberta antes de a aplicação aceitar pedidos: sem `RABBITMQ_URL` ou sem ligação inicial ao broker, o arranque falha e `/metrics` fica indisponível. No encerramento, a aplicação fecha a ligação. A ligação usa `connect_robust()` para recuperação após desconexões.

### Endpoints e métricas

| Método | Endpoint | Finalidade |
|---|---|---|
| GET | `/metrics` | Métricas em formato Prometheus |
| GET | `/docs` | Documentação interativa da API |

Após o arranque completo:

```bash
curl.exe http://localhost:8003/metrics
```

| Métrica | Tipo | Labels |
|---|---|---|
| `notifications_processed_total` | Counter | `status` (`SENT` ou `FAILED`) |
| `notification_processing_duration_seconds` | Histogram | Sem labels |

O histograma mede o processamento do serviço, incluindo os 100 ms simulados, tanto em sucesso como em falha. Não mede o tempo de espera na fila. Mensagens rejeitadas na validação não entram nas métricas de processamento. As séries do contador por estado aparecem quando esse estado é observado; os valores reiniciam com o processo. Para o histograma, são expostas séries `_bucket`, `_sum` e `_count`.

### Testes locais sem RabbitMQ

Executar os scripts como módulos, a partir da pasta `notification`, para resolver os imports do serviço:

```bash
cd notification
../.venv/Scripts/python.exe -m tests.test_order_created
../.venv/Scripts/python.exe -m tests.test_notification
../.venv/Scripts/python.exe -m tests.test_order_created_consumer
cd ..
```

- `test_order_created`: valida uma mensagem correta e rejeita tipo incorreto, identificador vazio e email em falta.
- `test_notification`: executa um sucesso e uma falha simulada, imprimindo contadores `SENT=1`, `FAILED=1` e duas observações de duração.
- `test_order_created_consumer`: verifica, com mocks, a confirmação após sucesso e a rejeição após mensagem inválida ou falha no serviço.

Os tracebacks registados para os casos de erro simulados são esperados. As métricas destes scripts pertencem ao respetivo processo e não são partilhadas com uma instância Uvicorn em execução.

### Docker e integração do grupo

Com Docker Desktop iniciado e o motor Linux disponível, construir a imagem **na raiz do repositório**:

```bash
docker build -t ticketmei-notification:local ./notification
```

A construção não precisa de RabbitMQ nem das dependências instaladas no `.venv`. O arranque do contentor precisa de RabbitMQ acessível e das variáveis de ambiente.

Na stack integrada (`docker-compose.yml` da raiz), o plugin
`rabbitmq_prometheus` é ativado por `rabbitmq/enabled_plugins`. O Prometheus
consulta `/metrics/detailed` com as famílias de métricas da fila e o vhost `/`.
O dashboard **TicketMEI Metrics** apresenta o total de mensagens, as mensagens
prontas e as não confirmadas na fila `order_created`, além do processamento das
notificações.

O `notification/compose.yaml` gerado pelo `docker init` é apenas um template
para execução isolada. A stack integrada da raiz executa o fluxo
Gateway → Order → RabbitMQ → Notification.

## Kubernetes — stack completa (Fase 3)

### Âmbito e pré-requisitos

Os manifestos Kubernetes cobrem Gateway, Catalog, Order, Notification,
RabbitMQ, Redis, Prometheus e Grafana no namespace `ticketmei`.

É necessário Docker Desktop com contentores Linux, Kubernetes ativado e
`kubectl` disponível. A validação foi realizada com o provisionador **Kubeadm**,
um nó e Kubernetes **v1.36.1**. Confirmar o contexto antes de aplicar recursos:

```powershell
kubectl config use-context docker-desktop
kubectl get nodes
kubectl get pods -n kube-system
```

O nó deve estar `Ready` e os componentes internos devem terminar o arranque.
Os comandos desta secção destinam-se a **PowerShell, na raiz do repositório**.
Não exigem ativar o ambiente virtual Python.

### Migrar e iniciar a stack completa

O Gateway é o ponto de entrada externo (`NodePort` 30080). Catalog, Order,
Notification, RabbitMQ e Redis comunicam através dos Services internos do
cluster. As imagens locais devem ser construídas antes de aplicar os Deployments;
o Kubernetes não usa automaticamente as imagens do Docker Compose.

Ativar Kubernetes no Docker Desktop, confirmar que o nó está `Ready` e criar
o namespace:

```powershell
kubectl config use-context docker-desktop
kubectl get nodes
kubectl apply -f k8s/namespace.yaml
```

Construir as imagens com as tags esperadas pelos manifestos:

```powershell
docker build -t ticketmei-gateway:k8s-local ./api-gateway
docker build -t ticketmei-catalog:k8s-local ./catalog
docker build -t ticketmei-order:k8s-local ./order
docker build -t ticketmei-notification:k8s-local ./notification
```

Antes de iniciar o RabbitMQ e os serviços de compra, criar os Secrets
`rabbitmq-credentials` e `rabbitmq-connection` conforme a secção RabbitMQ
abaixo. Usar as credenciais já existentes no broker; a URL do Secret deve
usar o endereço interno `rabbitmq:5672`.

Aplicar e aguardar primeiro a infraestrutura para que RabbitMQ e Redis estejam
disponíveis antes do arranque dos serviços dependentes:

```powershell
kubectl apply -f k8s/rabbitmq/
kubectl apply -f k8s/redis/
kubectl rollout status statefulset/rabbitmq -n ticketmei --timeout=180s
kubectl rollout status deployment/redis -n ticketmei --timeout=180s
```

Aplicar depois os serviços de aplicação e monitorização:

```powershell
kubectl apply -f k8s/catalog/
kubectl apply -f k8s/order/
kubectl apply -f k8s/notification/
kubectl apply -f k8s/gateway/
kubectl apply -f k8s/prometheus/
kubectl apply -f k8s/grafana/
```

Esperar que todos os workloads fiquem prontos e consultar o estado:

```powershell
kubectl rollout status statefulset/rabbitmq -n ticketmei --timeout=180s
kubectl rollout status deployment/redis -n ticketmei --timeout=180s
kubectl rollout status deployment/catalog -n ticketmei --timeout=180s
kubectl rollout status deployment/order -n ticketmei --timeout=180s
kubectl rollout status deployment/notification -n ticketmei --timeout=180s
kubectl rollout status deployment/api-gateway -n ticketmei --timeout=180s
kubectl rollout status deployment/prometheus -n ticketmei --timeout=180s
kubectl rollout status deployment/grafana -n ticketmei --timeout=180s
kubectl get pods,services,pvc -n ticketmei
```

| Serviço | Endereço local |
|---|---|
| API Gateway | <http://localhost:30080> |
| Eventos (via Gateway) | <http://localhost:30080/events> |
| Métricas do Gateway | <http://localhost:30080/metrics> |
| Prometheus | <http://localhost:30090> |
| Prometheus — estado dos targets | <http://localhost:30090/targets> |
| Grafana | <http://localhost:30300> |

Para validar uma compra e a publicação da notificação, executar:

```powershell
$eventos = Invoke-RestMethod "http://localhost:30080/events"
$corpo = @{
    event_id = $eventos[0].id
    quantity = 1
    email = "cliente@example.com"
} | ConvertTo-Json
$compra = Invoke-RestMethod -Method Post -Uri "http://localhost:30080/orders" -ContentType "application/json" -Body $corpo
$compra | Format-List
kubectl logs -n ticketmei deployment/notification --since=5m |
    Select-String -SimpleMatch $compra.order_id
```

Espera-se uma resposta `PENDING` e um registo `Notification sent` com o mesmo
`order_id`. O limite de pedidos do Gateway aplica-se também no Kubernetes.
Para diagnosticar falhas, consultar `kubectl describe pods -n ticketmei` e
`kubectl logs -n ticketmei deployment/<serviço>`.

### Organização e configuração

```text
k8s/
├── namespace.yaml
├── catalog/
│   ├── deployment.yaml
│   ├── service.yaml
│   └── events-configmap.yaml
├── gateway/
│   ├── deployment.yaml
│   └── service.yaml
├── notification/
│   ├── deployment.yaml
│   └── service.yaml
├── order/
│   ├── deployment.yaml
│   ├── pvc.yaml
│   └── service.yaml
├── rabbitmq/
│   ├── configmap.yaml
│   ├── service.yaml
│   └── statefulset.yaml
├── redis/
│   ├── deployment.yaml
│   └── service.yaml
├── prometheus/
│   ├── configmap.yaml
│   ├── deployment.yaml
│   ├── pvc.yaml
│   ├── rbac.yaml
│   └── service.yaml
└── grafana/
    ├── dashboards-configmap.yaml
    ├── dashboards/
    │   └── ticketmei-kubernetes.json
    ├── deployment.yaml
    ├── provisioning-configmap.yaml
    ├── pvc.yaml
    └── service.yaml
```

### Argo CD: sincronização automática

O Argo CD acompanha a branch `main` do repositório, procura
recursivamente manifestos em `k8s/` e sincroniza-os no namespace `ticketmei`.
O `AppProject` restringe o repositório e os recursos de cluster permitidos.
A sincronização automática aplica alterações, corrige desvios (`selfHeal`) e
remove recursos eliminados dos manifestos (`prune`). A primeira sincronização
coloca os workloads na escala definida nos YAMLs.

Instalar a versão estável fixada do Argo CD no contexto `docker-desktop`:

```powershell
kubectl config use-context docker-desktop
kubectl create namespace argocd --dry-run=client -o yaml | kubectl apply -f -
kubectl apply --server-side --force-conflicts -n argocd `
    -f https://raw.githubusercontent.com/argoproj/argo-cd/v3.6.1/manifests/install.yaml
kubectl rollout status deployment/argocd-server -n argocd --timeout=300s
kubectl apply -f argocd/project.yaml
kubectl apply -f argocd/application.yaml
kubectl get applications -n argocd
```

Cria um fine-grained personal access token limitado a `BlueDark67/Projeto_SD`, com apenas `Contents: Read`, e regista-o interativamente:

O estado da Application deve passar para `Synced` e `Healthy` depois de o Argo
ler o repositório e concluir a sincronização. A primeira sincronização inicia os
workloads definidos nos manifestos.

Para abrir a interface localmente, manter o seguinte comando a correr num
terminal:

```powershell
kubectl port-forward -n argocd service/argocd-server 8080:443
```

Abrir <https://localhost:8080>.

O certificado HTTPS de desenvolvimento é autoassinado. Os manifests das aplicações usam tags locais `k8s-local` até o workflow GHCR atualizar os deployments.

| Elemento | Gateway | Catalog | Order | Notification |
|---|---|---|---|---|
| Deployment / Service | `api-gateway` | `catalog` | `order` | `notification` |
| Réplicas no manifesto | 2 | 2 | 1 | 1 |
| Imagem de teste local | `ticketmei-gateway:k8s-local` | `ticketmei-catalog:k8s-local` | `ticketmei-order:k8s-local` | `ticketmei-notification:k8s-local` |
| Service interno | `api-gateway:8000` (NodePort 30080) | `catalog:8001` | `order:8002` | `notification:8003` |
| Configuração adicional | URLs internas de Catalog/Order e Redis | ConfigMap `catalog-events` | Secret `rabbitmq-connection` | Secret `rabbitmq-connection` |
| Porta local para testes por port-forward | 18000 | 18001 | 18002 | 18003 |

### Dados persistentes

Os volumes persistem os dados quando os pods/contentores são recriados, desde
que os PVCs ou volumes nomeados não sejam removidos.

| Componente | Dados | Armazenamento |
|---|---|---|
| Order | Compras e respetivos estados | SQLite no PVC `order-data` (1 GiB); volume nomeado `order-data` no Compose |
| RabbitMQ | Estado do broker e mensagens duráveis | PVC `data-rabbitmq-0` (1 GiB) no Kubernetes; volume `rabbitmq-data` no Compose |
| Prometheus | Séries temporais (retenção de sete dias) | PVC `prometheus-data` (2 GiB) no Kubernetes; volume `prometheus-data` no Compose |
| Grafana | Base de dados local, utilizadores e estado | PVC `grafana-data` (1 GiB) no Kubernetes; volume `grafana-data` no Compose |

O Order guarda as compras em SQLite no caminho definido por
`ORDER_DATABASE_PATH` (no Kubernetes, `/var/lib/order/orders.db`). O estado
`PENDING` é gravado antes da publicação no RabbitMQ; uma falha de publicação
fica registada como `FAILED`.

O Catalog serve eventos versionados no ConfigMap, o Gateway é stateless e o
Notification não mantém dados de negócio próprios. O Redis guarda apenas as
chaves temporárias do rate limiter; os seus dados não precisam de sobreviver a
um reinício.

Os serviços de aplicação usam `imagePullPolicy: IfNotPresent`, requests de
CPU/memória de `100m`/`128Mi` e limits de `500m`/`256Mi` por pod. As imagens
locais têm de estar disponíveis no nó; esta configuração foi testada com Kubeadm
no Docker Desktop.
As tags locais serão substituídas por imagens GHCR com Git SHA na integração CI/CD.

As probes HTTP usam `/metrics`. A startup probe permite aproximadamente 60 s
para Catalog e 120 s para Notification, enquanto o processo continuar em
execução. Readiness e liveness só começam após a startup probe passar. Avisos
iniciais de `connection refused` podem ocorrer antes de o Uvicorn estar pronto;
se persistirem, consultar os logs e eventos. Estas probes verificam a resposta
HTTP, não a ligação contínua do consumidor ao RabbitMQ.

### Executar RabbitMQ no cluster

O RabbitMQ usa um StatefulSet de uma réplica, armazenamento persistente de 1 GiB
e os plugins `rabbitmq_management` e `rabbitmq_prometheus`. O Service interno
`rabbitmq` disponibiliza AMQP na porta 5672, Management na 15672 e métricas na
15692. As credenciais são lidas do Secret `rabbitmq-credentials`; não guardar
credenciais em manifestos versionados.

Carregar as credenciais do `.env` local para o ambiente desta sessão PowerShell
e criar ou atualizar o Secret sem imprimir nem adicionar os valores ao Git:

```powershell
Get-Content .env | ForEach-Object {
    if ($_ -match '^\s*(RABBITMQ_USER|RABBITMQ_PASSWORD)\s*=\s*(.*)\s*$') {
        $name = $Matches[1]
        $value = $Matches[2].Trim().Trim('"').Trim("'")
        Set-Item "Env:$name" $value
    }
}
if (-not $env:RABBITMQ_USER -or -not $env:RABBITMQ_PASSWORD) {
    throw "RABBITMQ_USER e RABBITMQ_PASSWORD têm de estar definidos no .env."
}

$rabbitSecret = @{
    apiVersion = "v1"
    kind = "Secret"
    metadata = @{
        name = "rabbitmq-credentials"
        namespace = "ticketmei"
    }
    type = "Opaque"
    stringData = @{
        username = $env:RABBITMQ_USER
        password = $env:RABBITMQ_PASSWORD
    }
} | ConvertTo-Json -Depth 5
$rabbitSecret | kubectl apply -f -
$rabbitUserEncoded = [uri]::EscapeDataString($env:RABBITMQ_USER)
$rabbitPasswordEncoded = [uri]::EscapeDataString($env:RABBITMQ_PASSWORD)
$rabbitConnectionSecret = @{
    apiVersion = "v1"
    kind = "Secret"
    metadata = @{
        name = "rabbitmq-connection"
        namespace = "ticketmei"
    }
    type = "Opaque"
    stringData = @{
        RABBITMQ_URL = "amqp://${rabbitUserEncoded}:${rabbitPasswordEncoded}@rabbitmq:5672/"
    }
} | ConvertTo-Json -Depth 5
$rabbitConnectionSecret | kubectl apply -f -
Remove-Variable rabbitSecret
Remove-Variable rabbitConnectionSecret
Remove-Variable rabbitUserEncoded, rabbitPasswordEncoded
Remove-Item Env:RABBITMQ_USER, Env:RABBITMQ_PASSWORD
```

Aplicar e aguardar os recursos RabbitMQ:

```powershell
kubectl apply --dry-run=server -f k8s/rabbitmq/
kubectl apply -f k8s/rabbitmq/
kubectl rollout status statefulset/rabbitmq -n ticketmei --timeout=180s
kubectl get pods,services,pvc -n ticketmei
```

O manifesto retém o PVC quando o StatefulSet é reduzido ou removido. Para
aceder ao painel de gestão localmente, usar `kubectl port-forward -n ticketmei
service/rabbitmq 15672:15672`; para consultar métricas, encaminhar a porta
15692. A fila `order_created` é criada pelo Order e pelo Notification quando
estes serviços se ligam; o RabbitMQ não cria a fila por si só.

### Executar Redis no cluster

O Redis é executado como uma réplica num Deployment, com Service `ClusterIP`
acessível apenas dentro do cluster em `redis:6379`. O pod inclui Redis Exporter
na porta 9121; as annotations do pod permitem ao Prometheus existente descobri-lo
e recolher `/metrics`. O Redis não tem autenticação nem está exposto fora do
cluster; deve ser usado apenas por serviços internos.

Esta configuração desativa RDB e AOF. É adequada para o estado temporário do
rate limiter, que não precisa de sobreviver a reinícios; não a usar para dados
que exijam persistência.

```powershell
kubectl apply --dry-run=server -f k8s/redis/
kubectl apply -f k8s/redis/
kubectl rollout status deployment/redis -n ticketmei --timeout=120s
kubectl get pods,services -n ticketmei -l app=redis
```

O Gateway usa o Redis através de `redis://redis:6379/0` para partilhar o estado
do rate limiter entre réplicas.

### Executar Prometheus no cluster

O Prometheus recolhe métricas dos pods anotados no namespace `ticketmei`, as
métricas detalhadas da fila RabbitMQ, cAdvisor via API do Kubernetes e as
próprias métricas. A descoberta de pods usa o ServiceAccount `prometheus` e
RBAC com leitura de pods, services, endpoints e nodes. Os dados TSDB ficam no
PVC `prometheus-data` (2 GiB), com retenção de sete dias. O Service publica a
interface na porta `30090` (NodePort); também pode ser acedida por port-forward.

Os Deployments dos quatro serviços de aplicação incluem annotations de scrape;
RabbitMQ e Redis também expõem métricas. Para aplicar e aguardar o Prometheus:

```powershell
kubectl apply --dry-run=server -f k8s/prometheus/
kubectl apply -f k8s/prometheus/
kubectl rollout status deployment/prometheus -n ticketmei --timeout=120s
kubectl get pods,services,pvc -n ticketmei
kubectl port-forward -n ticketmei service/prometheus 19090:9090
```

Abrir <http://localhost:19090/targets> para verificar os targets. Depois de
alterar `prometheus.yml`, reiniciar o Deployment para carregar a nova
configuração:

```powershell
kubectl rollout restart deployment/prometheus -n ticketmei
kubectl rollout status deployment/prometheus -n ticketmei --timeout=120s
```

### Executar Grafana no cluster

O Grafana usa a datasource Prometheus em `http://prometheus:9090` e provisiona
os dashboards TicketMEI Metrics e TicketMEI Kubernetes na pasta `Monitoring`.
O PVC `grafana-data` persiste o estado da aplicação e o Service NodePort
expõe a interface na porta `30300`.

O manifesto de dashboards é gerado a partir dos dois ficheiros JSON. Ao alterar
qualquer dashboard, regenerar `dashboards-configmap.yaml` antes de aplicar:

```powershell
$dashboardManifest = kubectl create configmap grafana-dashboards `
    --from-file=ticketmei.json=.\grafana\provisioning\dashboards\ticketmei.json `
    --from-file=ticketmei-kubernetes.json=.\k8s\grafana\dashboards\ticketmei-kubernetes.json `
    --namespace=ticketmei --dry-run=client -o yaml
[System.IO.File]::WriteAllText(
    (Join-Path (Get-Location) "k8s\grafana\dashboards-configmap.yaml"),
    ($dashboardManifest -join "`n") + "`n"
)
```

Aplicar e verificar os recursos:

```powershell
kubectl apply --dry-run=server -f k8s/grafana/
kubectl apply -f k8s/grafana/
kubectl rollout status deployment/grafana -n ticketmei --timeout=180s
kubectl get pods,services,pvc -n ticketmei -l app=grafana
```

Aceder a <http://localhost:30300>. Numa instalação nova, iniciar com
`admin`/`admin` e alterar a password de imediato. Se o PVC já tiver dados,
usar a password definida anteriormente; não guardar passwords no manifesto.
O PVC existente preserva os utilizadores e restantes dados do Grafana.

### Executar e validar Catalog

```powershell
docker build -t ticketmei-catalog:k8s-local ./catalog
kubectl apply -f k8s/namespace.yaml
kubectl apply --dry-run=server -f k8s/catalog/
kubectl apply -f k8s/catalog/
kubectl rollout status deployment/catalog -n ticketmei --timeout=120s
kubectl get pods -n ticketmei -l app=catalog -o wide
kubectl get services -n ticketmei
```

O ConfigMap versionado contém 100 eventos válidos e é montado como ficheiro
de leitura em `/app/data/events.json`, através de `subPath`. Todas as réplicas
usam o mesmo conjunto. O seeder preserva os dados válidos no arranque; dados
inválidos que o obriguem a tentar escrever nesse ficheiro impedem o arranque.
O ConfigMap não substitui o ficheiro `venue_types.json` incluído na imagem.

Para aceder a partir do Windows, manter este comando num terminal dedicado:

```powershell
kubectl port-forward -n ticketmei service/catalog 18001:8001
```

Noutro terminal:

```powershell
curl.exe -f http://localhost:18001/events/1
curl.exe -f http://localhost:18001/metrics
```

Para comparar os dados devolvidos diretamente pelas duas réplicas:

```powershell
$podsCatalog = (kubectl get pods -n ticketmei -l app=catalog -o json |
    ConvertFrom-Json).items.metadata.name

foreach ($podCatalog in $podsCatalog) {
    Write-Host "`nPod: $podCatalog"
    kubectl exec -n ticketmei $podCatalog -- python -c "import json, hashlib; from urllib.request import urlopen; events=json.load(urlopen('http://localhost:8001/events')); canonical=json.dumps(events, sort_keys=True, ensure_ascii=True).encode(); print('Eventos:', len(events)); print('SHA-256:', hashlib.sha256(canonical).hexdigest())"
}

kubectl get endpointslices -n ticketmei -l kubernetes.io/service-name=catalog -o wide
```

Esperam-se 100 eventos e o mesmo SHA-256 em ambos os pods. Os endpoints do
Service devem incluir os IPs dos dois pods prontos. O port-forward encaminha
para um pod selecionado; por si só, não valida ambas as réplicas.

Uma alteração do ConfigMap montado por `subPath` não atualiza o ficheiro dos
pods existentes. Após atualizar e validar `events-configmap.yaml`, aplicar o
ConfigMap e recriar os pods para que o repository carregue os novos dados:

```powershell
kubectl apply -f k8s/catalog/events-configmap.yaml
kubectl rollout restart deployment/catalog -n ticketmei
kubectl rollout status deployment/catalog -n ticketmei --timeout=120s
```

### Notification: contrato da ligação RabbitMQ

Construir a imagem e validar os manifestos:

```powershell
docker build -t ticketmei-notification:k8s-local ./notification
kubectl apply --dry-run=server -f k8s/notification/
```

O dry-run não cria recursos nem comprova a existência do Secret ou do broker.
Antes do arranque, deve existir no namespace `ticketmei` o Secret
`rabbitmq-connection`, com a chave `RABBITMQ_URL`. O Deployment define a fila
`order_created`, declarada como durável pelo consumidor.

Na stack Kubernetes completa, a URL aponta para o Service RabbitMQ do cluster
(`rabbitmq:5672`), com as credenciais existentes e o virtual host correto. O
Kubernetes não importa o `.env` do Compose; criar os Secrets explicitamente e
nunca versionar credenciais.

### Teste temporário: RabbitMQ do Compose → Notification Kubernetes

Este teste usa Gateway, Order e RabbitMQ no Compose e apenas Notification no
cluster. Não comprova o fluxo completo dentro de Kubernetes. No Docker Desktop,
o pod acede ao broker publicado no Windows por `host.docker.internal:5672`.

Com a stack Compose em execução, criar o Secret sem imprimir as credenciais:

```powershell
$configCompose = docker compose config --format json | ConvertFrom-Json
$urlRabbit = $configCompose.services.notification.environment.RABBITMQ_URL.Replace(
    "@rabbitmq:5672/",
    "@host.docker.internal:5672/"
)
$secretNotification = @{
    apiVersion = "v1"
    kind = "Secret"
    metadata = @{
        name = "rabbitmq-connection"
        namespace = "ticketmei"
    }
    type = "Opaque"
    stringData = @{ RABBITMQ_URL = $urlRabbit }
}
$secretNotification | ConvertTo-Json -Depth 5 | kubectl apply -f -
```

Este comando cria ou atualiza o Secret de teste; não o usar para substituir uma
ligação final já configurada pelo grupo. Se o Deployment já estiver em execução,
uma alteração do Secret usado como variável de ambiente requer reiniciar os pods.

Parar o consumidor Compose antes de iniciar o consumidor Kubernetes, evitando
que a mensagem de teste seja consumida pela instância errada:

```powershell
docker compose stop notification
kubectl apply -f k8s/notification/
kubectl rollout status deployment/notification -n ticketmei --timeout=180s
kubectl logs -n ticketmei deployment/notification --tail=30
```

Deve aparecer nos logs `Notification consumer started: queue=order_created`.
Se for necessário atualizar a ligação de um pod já existente, usar
`kubectl rollout restart deployment/notification -n ticketmei` e aguardar o rollout.

Criar uma compra pelo Gateway do Compose e procurar o mesmo ID nos logs Kubernetes:

```powershell
$eventos = Invoke-RestMethod "http://localhost:8000/events"
$corpo = @{
    event_id = $eventos[0].id
    quantity = 1
    email = "cliente@example.com"
} | ConvertTo-Json
$compra = Invoke-RestMethod -Method Post -Uri "http://localhost:8000/orders" -ContentType "application/json" -Body $corpo
$compra | Format-List
kubectl logs -n ticketmei deployment/notification --since=5m |
    Select-String -SimpleMatch $compra.order_id
```

O resultado esperado nos logs é `Notification sent: order_id=<ID> status=SENT`.
A compra mantém o estado `PENDING`: o envio simulado não atualiza o estado no
Order. O endpoint Order responde HTTP 202 após publicar a mensagem.

Num terminal dedicado, abrir o endpoint HTTP da instância Kubernetes:

```powershell
kubectl port-forward -n ticketmei service/notification 18003:8003
```

Noutro terminal, verificar as métricas e a fila:

```powershell
$metricas = (Invoke-WebRequest -UseBasicParsing "http://localhost:18003/metrics").Content
$metricas -split "`n" |
    Select-String '^(notifications_processed_total|notification_processing_duration_seconds_(count|sum))'
docker compose exec rabbitmq rabbitmqctl list_queues name messages_ready messages_unacknowledged consumers
```

Cada sucesso incrementa `notifications_processed_total{status="SENT"}` e o
`_count` do histograma, acrescentando aproximadamente 0,1 s ao `_sum`. Sem outras
compras em curso, esperam-se zero mensagens prontas, zero por confirmar e um
consumidor. A linha `Timeout: 60.0 seconds ...` do `rabbitmqctl` indica o limite
de espera do comando, não uma falha quando a listagem termina normalmente.

Enquanto Notification estiver parado no Compose, o respetivo target do
Prometheus do Compose fica indisponível. Consultar `/metrics` por port-forward
não configura automaticamente a recolha pelo Prometheus no cluster.

Para terminar o teste e voltar ao consumidor Compose:

```powershell
kubectl scale deployment/notification -n ticketmei --replicas=0
kubectl wait --for=delete pod -n ticketmei -l app=notification --timeout=120s
docker compose start notification
```

Terminar os port-forwards com `Ctrl+C` nos respetivos terminais. A redução para
zero réplicas é temporária: o manifesto continua a definir uma, e uma nova
aplicação do manifesto volta a iniciar o consumidor Kubernetes. Coordenar esta
operação quando ArgoCD estiver ativo, pois a sincronização pode repor as réplicas.

### Validação e estado da migração

A migração local foi validada no Kubernetes do Docker Desktop: os oito
componentes iniciaram, os endpoints do Gateway, Prometheus e Grafana responderam,
e os 11 targets Prometheus ficaram `up`. Uma compra enviada por
`http://localhost:30080/orders` respondeu `PENDING` e foi consumida pelo
Notification no mesmo cluster, confirmada pelo `order_id` nos logs.

Esta validação confirma a execução manual das imagens locais e dos manifestos;
não substitui testes automatizados. A publicação das imagens no GHCR com tags
por Git SHA e o deployment automático via GitHub Actions/ArgoCD continuam fora
desta migração manual.

## Apoio de IA

Foi utilizado OpenAI Codex como apoio ao desenvolvimento e à validação de
Catalog e Notification, à preparação dos respetivos manifestos Kubernetes e à
redação desta documentação. A utilização nas restantes componentes deve ser
completada pelos respetivos autores.

## Trabalho realizado por

| Nome | Número de aluno |
|---|---|
| Guilherme Pedro | 2124623 |
| Jorge Jesus | 2120022 |
| Leonardo Ferreira | 2122422 |
