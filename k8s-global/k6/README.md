# Janela de testes k6 no cluster global

O Job está inativo enquanto o [Kustomize principal](../kustomization.yaml) não incluir esta pasta. Os testes usam os serviços reais do grupo no namespace `grupo05`. A configuração normal não publica portas internas nem instala o Job.

## Antes da janela

Reservar pelo menos 25 minutos sem outras compras, confirmar a autorização para o ensaio no cluster partilhado e verificar recursos e espaço livre. O Job pede 250 mCPU e 512 MiB de memória, com limites de 2 CPUs e 2 GiB. Estes valores são uma estimativa para 1 000 VUs. A quota do namespace e o desempenho no NFS ainda precisam de validação.

As compras consomem stock de teste e persistem em SQLite. As mensagens seguem para o RabbitMQ do grupo. As 980 recusas e o atraso de 10 s afetam todas as compras enquanto estiverem ativos. O Job lê e altera a configuração do ensaio através da rede interna. Confirmar previamente que é possível repor o Payment em caso de interrupção.

## Preparar a revisão da janela

1. Na raiz do projeto, com Python 3 e PyYAML, correr `python k8s-global/k6/prepare_catalog.py`. É criado `k8s-global/k6/events-k6.json` com os eventos globais originais e os 50 eventos de teste do catálogo local. O gerador recusa IDs sobrepostos ou um ficheiro de saída já existente.
2. Em `k8s-global/kustomization.yaml`, acrescentar `  - k6` à lista `resources`. No gerador `catalog-events`, substituir a linha `      - catalog/events.json` por `      - events.json=k6/events-k6.json`. Manter o ficheiro original intacto.
3. Executar `kubectl kustomize k8s-global` e confirmar um único Job `k6`, os nove scripts, as três políticas de rede de teste, o catálogo alargado e `LOCAL_TEST_EVENTS=true`. Esta variável seleciona os IDs de teste também no global. Sem ela, o script pode tentar redefinir o stock do evento 100.
4. Para uma janela parcial, alterar o argumento `SUITE=all` do [Job](kustomization.yaml) para `SUITE=saga`, `SUITE=part1` ou `SUITE=resilience`. Para o perfil de erros, acrescentar `"-e", "FAULT_MODE=errors"` antes de `"/scripts/load-test.js"`. Não sobrepor ensaios.

## Executar e observar

Publicar a revisão da janela no ramo acompanhado pelo Argo CD apenas no início da janela autorizada. A aplicação `grupo05-ticketmei` acompanha `main`. A publicação deve incluir o catálogo gerado e a alteração do Kustomize juntamente com estes ficheiros e os scripts referenciados. Preparar previamente a revisão que desfaz a ativação.

O Argo CD sincroniza primeiro o catálogo e as políticas e só depois cria o Job na onda 2. A mudança do catálogo reinicia o Catalog com estratégia Recreate e pode interromper brevemente as consultas. O Job não tem repetição automática nem prazo de eliminação após conclusão. Não apagar manualmente um Job ainda presente em Git, pois o Argo CD pode voltar a criá-lo.

Consultar os logs do Pod do Job no Argo CD antes de encerrar a janela. Registar o código de saída, os limiares, as verificações por cenário, as iterações perdidas e as latências. Na Saga, confirmar também 20 compras, 980 compensações, 1 000 verificações de persistência e zero bilhetes disponíveis. No Grafana, observar o circuito, os contadores de compensação e a fila. A suite interna contacta o Gateway pelo Service e não testa a preservação do IP no Traefik. Manter a verificação externa de `rate-limit.js` separada.

## Encerrar

1. Esperar que o Job termine e guardar os logs. Em caso de interrupção, confirmar a reposição do Payment antes de reabrir as compras. A partir de um cliente interno autorizado, usar `POST http://payment:8004/payments/configure-faults?declines=0` com JSON `{"error_rate":0,"delay_seconds":0}`. Um reinício controlado só do Payment também repõe a configuração em memória.
2. Reverter a revisão de ativação, retirando `k6` dos recursos e restaurando a referência `catalog/events.json`. Retirar o ficheiro gerado da revisão. Confirmar a remoção do Job, ConfigMap dos scripts e três políticas pelo Argo CD e o regresso do catálogo normal. Os registos de teste permanecem nas bases de dados.
3. Confirmar `Synced` e `Healthy`, o circuito fechado e o escoamento da fila. Para repetir, fazer nova ativação após a remoção do Job anterior. O script escolhe o primeiro evento de Saga com os 20 bilhetes livres.

Preparação e verificação local assistidas pelo OpenAI Codex.
