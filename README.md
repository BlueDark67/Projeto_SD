# Projeto_SD

Projeto de Sistemas Distribuídos — TicketMEI, plataforma de venda de bilhetes para eventos.

## Stack Docker Compose

Na raiz do repositório, iniciar a stack base:

```bash
docker compose config --quiet
docker compose up -d --build
docker compose ps
```

O Gateway encaminha `GET /events` para o Catalog através da rede interna do Compose.
RabbitMQ e Notification arrancam na stack base. O Order é opcional (perfil
`order`) e pode ser iniciado mais tarde para ativar o fluxo de compras:

```bash
docker compose --profile order up -d --build order
```

Order publica na fila `order_created`, consumida pelo Notification. O Gateway já está configurado com `ORDER_URL=http://order:8002`.
Prometheus recolhe métricas dos serviços ativos e da fila RabbitMQ a cada cinco segundos.
O Grafana provisiona automaticamente a datasource Prometheus e o dashboard.

| Serviço | Endereço local |
|---|---|
| API Gateway | <http://localhost:8000> |
| Eventos (via Gateway) | <http://localhost:8000/events> |
| Métricas do Gateway | <http://localhost:8000/metrics> |
| Catalog | <http://localhost:8001> |
| Métricas do Catalog | <http://localhost:8001/metrics> |
| Order (iniciar perfil `order`) | <http://localhost:8002> |
| Métricas do Order (iniciar perfil `order`) | <http://localhost:8002/metrics> |
| Notification | <http://localhost:8003/metrics> |
| RabbitMQ Management | <http://localhost:15672> |
| Métricas do RabbitMQ | <http://localhost:15692/metrics/detailed?family=queue_coarse_metrics&family=queue_consumer_count&family=queue_metrics&vhost=%2F> |
| Prometheus | <http://localhost:9090> |
| Grafana | <http://localhost:3000> |

Abrir o dashboard **TicketMEI Metrics** na pasta **Monitoring** no Grafana. Para
parar os serviços sem apagar os dados persistentes, executar `docker compose down`.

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

Este Compose executa apenas o Catalog. Na integração do grupo, Gateway e Catalog deverão partilhar uma rede Docker e o Gateway deverá receber `CATALOG_URL=http://catalog:8001`. O Prometheus deverá recolher `http://catalog:8001/metrics` nessa rede. A configuração conjunta do Compose, Prometheus e Grafana é uma etapa separada.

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
└── compose.yaml                # Template local; integração RabbitMQ pendente
```

### Contrato da mensagem e processamento

O contrato atual é **provisório**, a alinhar com o serviço Order:

```json
{
  "type": "OrderCreated",
  "order_id": "123",
  "email": "cliente@example.com"
}
```

`type` deve ser exatamente `OrderCreated`; `order_id` e `email` devem ser strings não vazias. O modelo atual não valida o formato do email nem rejeita strings compostas apenas por espaços. A origem do email deve ser acordada com a implementação de Order.

1. O consumidor valida o JSON recebido com o modelo `OrderCreated`.
2. O serviço simula o envio com `await asyncio.sleep(0.1)`.
3. Em sucesso, regista `order_id` e `status=SENT` nos logs e incrementa o contador correspondente.
4. Em falha de processamento, regista a exceção e `status=FAILED`, incrementa o contador e propaga o erro ao consumidor.
5. O consumidor confirma o sucesso com `ack()`; mensagens inválidas ou falhas de processamento são rejeitadas com `reject(requeue=False)`.

Não há repetição automática dessas mensagens rejeitadas. Sem configuração de encaminhamento para uma fila de mensagens rejeitadas (dead-letter), são descartadas. Esta política deve ser acordada com o grupo antes da integração. Não existe deduplicação de mensagens atualmente.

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
para execução isolada. O Order fica parado até ser iniciado explicitamente com
o perfil `order`; RabbitMQ e Notification já estão ativos na stack base.

## Trabalho realizado por

| Nome | Número de aluno |
|---|---|
| Guilherme Pedro | 2124623 |
| Jorge Jesus | 2120022 |
| Leonardo Ferreira | 2122422 |
