# Projeto_SD

Projeto de Sistemas Distribuídos — TicketMEI, plataforma de venda de bilhetes para eventos.

## Fase 1 — Gateway, Catalog e monitorização

Na raiz do repositório, iniciar os serviços e a monitorização com Docker Compose:

```bash
docker compose config --quiet
docker compose up -d --build
docker compose ps
```

O Gateway encaminha `GET /events` para o Catalog através da rede interna do Compose.
O Prometheus recolhe as métricas dos dois serviços a cada cinco segundos.
O Grafana provisiona automaticamente a datasource Prometheus e o dashboard da fase 1.

| Serviço | Endereço local |
|---|---|
| API Gateway | <http://localhost:8000> |
| Eventos (via Gateway) | <http://localhost:8000/events> |
| Métricas do Gateway | <http://localhost:8000/metrics> |
| Catalog | <http://localhost:8001> |
| Métricas do Catalog | <http://localhost:8001/metrics> |
| Prometheus | <http://localhost:9090> |
| Grafana | <http://localhost:3000> |

Abrir o dashboard **TicketMEI Metrics** na pasta **Monitoring** no Grafana. Estão incluídos painéis de pedidos por segundo, latências p95 e p99 e taxa de erros HTTP para o Gateway e para o Catalog. Para encerrar os serviços, executar `docker compose down`; os dados persistentes do Prometheus e Grafana permanecem nos volumes do Compose.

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

## Trabalho realizado por

| Nome | Número de aluno |
|---|---|
| Guilherme Pedro | 2124623 |
| Jorge Jesus | 2120022 |
| Leonardo Ferreira | 2122422 |
