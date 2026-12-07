# Integração do Inventory na stack (proposta)

Para: Pessoa 3 (infraestrutura). Data: 07/12/2026.

O repositório já inclui o Inventory no Compose, na recolha do Prometheus, nos manifestos Kubernetes e na publicação pelo CI. Os exemplos abaixo registam a proposta original. A configuração atual do Compose mantém a porta 8005 interna e usa o healthcheck do Dockerfile. Os ficheiros em `k8s/inventory/` incluem também o ConfigMap do caminho SQLite. O carregamento de stock no teste k6 continua pendente.

Resumo: porta 8005, uma réplica e um processo (SQLite), volume em `/var/lib/inventory`, utilizador 10001. O Dockerfile já define `INVENTORY_DATABASE_PATH`.

## 1. `docker-compose.yml`

Novo serviço:

```yaml
services:
  inventory:
    build: ./inventory
    container_name: inventory
    volumes:
      - inventory-data:/var/lib/inventory
    ports:
      - "8005:8005"
    networks:
      - ticketmei-net
    healthcheck:
      test:
        - CMD
        - python
        - -c
        - "from urllib.request import urlopen; urlopen('http://localhost:8005/metrics', timeout=2).close()"
      interval: 10s
      timeout: 5s
      retries: 5
      start_period: 20s
```

Além disso:

- em `volumes:`, acrescentar `inventory-data:`;
- em `prometheus.depends_on`, acrescentar `- inventory`;
- quando o Order passar a chamar o Inventory: no serviço `order`, acrescentar `INVENTORY_URL: http://inventory:8005` (confirmar o nome da variável com a Pessoa 1) e `inventory` em `depends_on` com `condition: service_healthy`.

## 2. `prometheus.yml` (só Compose)

```yaml
scrape_configs:
  - job_name: 'inventory'
    static_configs:
      - targets: ['inventory:8005']
```

No Kubernetes não há alterações: o Prometheus descobre o pod pelas anotações.

## 3. `k8s/inventory/` (pasta nova)

O Argo CD lê `k8s/` de forma recursiva, por isso não é preciso alterar `argocd/`.

`deployment.yaml`. A imagem `k8s-local` é um marcador que o CI substitui pela etiqueta `sha-…`:

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory
  namespace: ticketmei
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels:
      app: inventory
  template:
    metadata:
      labels:
        app: inventory
      annotations:
        prometheus.io/scrape: "true"
        prometheus.io/port: "8005"
        prometheus.io/path: /metrics
    spec:
      enableServiceLinks: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        fsGroupChangePolicy: OnRootMismatch
      containers:
        - name: inventory
          image: ticketmei-inventory:k8s-local
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8005
          securityContext:
            allowPrivilegeEscalation: false
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 256Mi
          volumeMounts:
            - name: inventory-data
              mountPath: /var/lib/inventory
          startupProbe:
            httpGet:
              path: /metrics
              port: http
            periodSeconds: 2
            timeoutSeconds: 2
            failureThreshold: 30
          readinessProbe:
            httpGet:
              path: /metrics
              port: http
            periodSeconds: 5
            timeoutSeconds: 2
          livenessProbe:
            httpGet:
              path: /metrics
              port: http
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 5
      volumes:
        - name: inventory-data
          persistentVolumeClaim:
            claimName: inventory-data
```

`service.yaml`:

```yaml
apiVersion: v1
kind: Service
metadata:
  name: inventory
  namespace: ticketmei
spec:
  type: ClusterIP
  selector:
    app: inventory
  ports:
    - name: http
      port: 8005
      targetPort: http
```

`pvc.yaml`:

```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: inventory-data
  namespace: ticketmei
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 1Gi
```

`networkpolicy.yaml` (só o Order e o Prometheus chegam ao Inventory):

```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: inventory-ingress
  namespace: ticketmei
spec:
  podSelector:
    matchLabels:
      app: inventory
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: order
        - podSelector:
            matchLabels:
              app: prometheus
      ports:
        - protocol: TCP
          port: 8005
```

## 4. `.github/workflows/ci.yml`

Acrescentar o Inventory nos mesmos sítios onde está o Payment:

| Sítio | Acrescentar |
|---|---|
| `filters` | `inventory:` com `- 'inventory/**'` e `- 'k8s/inventory/deployment.yaml'` |
| `env` do passo da matriz | `INVENTORY_CHANGED: ${{ steps.filter.outputs.inventory }}` |
| Lista de `workflow_dispatch` | `{"service":"inventory","image":"ticketmei-inventory"}` |
| Comando `jq` | `--arg inventory "$INVENTORY_CHANGED"` e a linha `if $inventory == "true" then …` (com vírgula na linha anterior) |
| Dicionário `services` em Python | `"inventory": ("k8s/inventory/deployment.yaml", "ticketmei-inventory"),` |
| `git add` do último passo | `k8s/inventory/deployment.yaml` |

Quando o Order chamar o Inventory, o teste k6 do CI precisa de stock. Acrescentar antes do passo "Run k6 load test":

```yaml
- name: Seed inventory stock
  run: docker compose exec -T inventory python -m seeds.seed_stock --catalog-url http://catalog:8001
```

## 5. Carregar o stock

Sem stock, o `reserve` responde 404. O script já vai dentro da imagem e fala com o Inventory pelo próprio contentor.

Compose:

```bash
docker compose exec inventory python -m seeds.seed_stock --catalog-url http://catalog:8001
```

Kubernetes:

```bash
kubectl exec -n ticketmei deploy/inventory -- python -m seeds.seed_stock --catalog-url http://catalog:8001
```

Para o teste k6 da Saga, juntar `--test-event-id 1` (repõe o evento 1 com 20 bilhetes).

É um passo manual de propósito: correr o carregamento duas vezes em simultâneo pode apagar reservas. Automatizá-lo no cluster exige primeiro uma operação no Inventory que só crie o stock se ele não existir.

## Verificar antes de dar por concluído

- **Visibilidade do pacote:** os manifestos não usam `imagePullSecrets`. Depois da primeira publicação, confirmar no GitHub que `ticketmei-inventory` é público, como os restantes, ou o cluster não descarrega a imagem.
- **Primeira sincronização:** entre o merge e o commit do CI com a etiqueta, o pod fica em `ImagePullBackOff`. Deve recuperar sozinho.
- **Cluster global:** confirmar que há `kubectl exec` para carregar o stock e armazenamento para o PVC.

Ficaram de fora o dashboard do Grafana e o alerta `InventoryDown`.
