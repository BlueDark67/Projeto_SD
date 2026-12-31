# TicketMEI no cluster global da UMa

A aplicação [grupo05-ticketmei no Argo CD](http://argocd.10.2.15.161.nip.io/applications/argocd/grupo05-ticketmei) acompanha a pasta `k8s-global` de `main`. O projeto e o namespace de destino são `grupo05`. Os endereços abaixo requerem acesso à rede da universidade.

## Utilizar a API

O Traefik encaminha apenas `/events` e `/orders` para o Gateway. Para testar sem criar encomendas, consultar [os eventos](http://grupo05.10.2.15.161.nip.io/events) ou [o evento 1](http://grupo05.10.2.15.161.nip.io/events/1).

| Método | Caminho | Resultado esperado |
| --- | --- | --- |
| GET | `/events` | Catálogo de 100 eventos |
| GET | `/events/{id}` | Detalhes do evento ou 404 |
| POST | `/orders` | Compra simulada de 1 a 4 bilhetes |
| GET | `/orders/{id}` | Estado da encomenda |

O Gateway usa o IP encaminhado pelo Traefik para limitar as compras a cinco pedidos por segundo por IP. O Redis guarda os contadores temporários. O endereço de confiança do Uvicorn pressupõe a rede de pods `10.42.0.0/16` e a política de entrada identifica o Traefik em `kube-system`. Os serviços internos, as métricas e a configuração de falhas do Payment ficam fora do Ingress.

**Limitação observada na rede da universidade.** Na mesma ligação, o sexto pedido em menos de um segundo devolveu 429 com `Retry-After: 1`. Em ligações separadas do mesmo cliente, o Gateway recebeu três IPs internos diferentes e os seis pedidos chegaram à validação. O limite aplica-se ao IP recebido. Para garantir um contador por IP de cliente entre ligações, a infraestrutura partilhada precisa de preservar a origem até ao Traefik. Essa configuração está fora do namespace `grupo05`.

### Verificar o IP de origem

1. A partir de um cliente externo e sem outras compras desse IP, executar `k6 run -e BASE_URL=http://grupo05.10.2.15.161.nip.io k6/rate-limit.js`. Esperam-se cinco respostas 422, uma 429 e, após 1,1 s, outra 422. A [suite interna](k6/README.md) contacta o Service e não percorre o Ingress.
2. Se faltarem os 429, comparar o IP recebido pelo balanceador, pelo Traefik e pelo Gateway nas seis ligações. A administração do cluster pode assim identificar onde a origem muda. Manter a confiança em cabeçalhos encaminhados restrita aos proxies autorizados.
3. Se a tradução de endereços acontecer no encaminhamento entre nós, a administração pode avaliar `spec.externalTrafficPolicy: Local` no **Service externo do Traefik**, garantindo que o balanceador só envia tráfego para nós com endpoints locais prontos. Ver [preservação do IP de origem no Kubernetes](https://kubernetes.io/docs/tutorials/services/source-ip/). Se a origem já chegar alterada ao cluster, é preciso preservá-la no balanceador anterior. O Service interno do Gateway fica inalterado.
4. Após a correção, repetir o teste externo e confirmar que dois clientes com IPs distintos têm contadores independentes.

## Publicação

1. A primeira instalação regista [application.yaml](application.yaml) no Argo CD. A aplicação já está registada. Este ficheiro fica fora dos recursos que o Kustomize instala no namespace.
2. O workflow do repositório publica as imagens alteradas no GHCR e atualiza cada `deployment.yaml` com a etiqueta do commit. O Argo CD sincroniza as alterações de `main` e corrige desvios automaticamente.
3. Para validar os manifestos sem alterar o cluster, executar `kubectl kustomize k8s-global` na raiz do repositório. Para verificar a publicação, confirmar a revisão de `main`, os estados `Synced` e `Healthy` e os nove pods no Argo CD.

O Inventory usa um StatefulSet de três réplicas e o Service headless `inventory-headless`. Cada pod monta o seu próprio diretório no volume NFS `ticketmei-data` de 1 GiB, de `inventory-0/` a `inventory-2/`. O Service `inventory:8005` aponta para `inventory-0` enquanto faltar o consenso Raft. Antes de atualizar, consultar as [indicações sobre os dados da fase 2](../README.md#inventory).

Os restantes serviços usam uma réplica e a estratégia `Recreate`. O Order e o Payment guardam as bases SQLite em diretórios separados do mesmo volume NFS. O Argo CD preserva o volume ao remover recursos. O catálogo vem de [events.json](catalog/events.json).

O Order e o Notification usam o vhost `/grupo05` do RabbitMQ da universidade. As credenciais vêm do Secret existente `grupo05-user-user-credentials` pelas chaves `username` e `password`. O Git contém apenas as referências a essas chaves.

## Monitorização

O [ServiceMonitor](monitoring.yaml) com a etiqueta `release: kube-prometheus-stack` recolhe `/metrics` dos seis microsserviços, do coletor da fila e do redis-exporter a cada 15 segundos. A consulta `up{namespace="grupo05"}` deve devolver dez séries com valor 1, incluindo as três réplicas do Inventory descobertas pelo Service headless.

O [coletor](notification/queue_metrics.py) reutiliza a imagem do Notification. A cada 10 segundos consulta passivamente a fila `order_created` por AMQP e mede as mensagens por entregar e os consumidores ligados. Mensagens entregues que aguardam confirmação ficam fora da contagem. Se a fila estiver indisponível, o coletor deixa de publicar esses valores até recuperar a ligação.

Os quatro dashboards foram importados na pasta **Grupo05** do Grafana. O Argo CD gere os manifestos Kubernetes. Para atualizar os dashboards, importar os JSON de [grafana](grafana/) nessa pasta, mantendo os respetivos UIDs e a fonte de dados `prometheus`.

- [Serviços e pagamentos](http://grafana.10.2.15.161.nip.io/d/grupo05-ticketmei/ticketmei-7c-grupo05-7c-servicos-e-pagamentos) mostra débito, latências, erros, compras, notificações, fila, pagamentos e Circuit Breaker.
- [Sagas e inventário](http://grafana.10.2.15.161.nip.io/d/grupo05-saga/ticketmei-7c-grupo05-7c-sagas-e-inventario) mostra transações, compensações, latência e bilhetes disponíveis por evento.
- [Kubernetes](http://grafana.10.2.15.161.nip.io/d/grupo05-ticketmei-k8s/ticketmei-7c-grupo05-7c-kubernetes) mostra os alvos, CPU, memória, throttling e Redis.
- [RabbitMQ](http://grafana.10.2.15.161.nip.io/d/grupo05-rabbitmq/ticketmei-7c-grupo05-7c-rabbitmq) mostra mensagens prontas e consumidores de order_created. O Prometheus partilhado não fornece as métricas administrativas do broker local para o vhost do grupo.

Para analisar um ensaio k6, selecionar o intervalo que inclui as compras. O teste events.js só exercita Gateway e Catalog. O teste orders.js cria compras e gera atividade no Order, Inventory, Payment e Notification. O gráfico de RPS usa uma escala logarítmica simétrica e a legenda mostra o máximo no intervalo para destacar séries com pouco tráfego. Sem novas observações, os percentis de latência podem ficar vazios.

As consultas filtram o namespace `grupo05`. O Prometheus guarda a rota HTTP da aplicação em `exported_endpoint` porque usa `endpoint` para identificar a porta de recolha. O Inventory usa a etiqueta `route`.

Implementação, configuração dos dashboards e validação assistidas pelo OpenAI Codex.
