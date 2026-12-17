# Persistência e idempotência de Payment

Estado: **desenho alvo, persistência e coordenação implementadas nas etapas 5–6**, em 17/11/2026. SQLite, uma réplica e um processo foram escolhidos pelo utilizador. O documento nasceu na etapa 2; a aprovação externa das Pessoas 1 e 3 continua pendente.

Este documento concretiza as regras do [contrato HTTP](payment-api-contract.md). Define como guardar pagamentos simulados e impedir sucessos duplicados.

**Implementado e verificado na etapa 5:** factory/lifespan, esquema abaixo, WAL/NORMAL, chaves estrangeiras, operações em threads, transações curtas, associação permanente do montante, gravação de SUCCESS, recuperação sequencial 200, conflito 409 e erros técnicos 500. Os 29 testes passaram, incluindo rollback no commit, restrições, configuração e recuperação noutra aplicação. Uvicorn real confirmou recuperação após reinício. A configuração de caminho explícito da factory prevalece sobre PAYMENT_DATABASE_PATH; sem ambos usa data/payments.db. Caminhos vazios e :memory: são rejeitados.

**Implementado e verificado na etapa 6:** locks por compra com contagem de referências, espera de duplicados sem timeout interno, limpeza em finally e conclusão de operações em threads antes de propagar cancelamentos, incluindo repetidos. Os 40 testes passaram. Uvicorn real confirmou um 201 e dezanove 200 para 20 pedidos simultâneos iguais, um sucesso guardado, conflito 409 e recuperação após reinício. Etapa 7 acrescentou configuração imutável de falhas/atrasos em memória por serviço, reiniciada a zero e independente de SQLite. Etapa 8 aplica error_rate a um snapshot por tentativa, persiste FAILED/SUCCESS, permite novas tentativas após falha e preserva o sucesso original sem novo sorteio. Os 63 testes e Uvicorn real passaram. Etapa 9 aplica atrasos com asyncio.sleep fora de transações; gera timestamp após a espera, preserva snapshot e cancela sem resultado final fictício. Os 75 testes passaram e a verificação Uvicorn de 10 s mediu 10,047 s, com reposição para nova compra em 0,031 s. Etapa 12 validou volume nomeado local em /var/lib/payment com UID/GID 10001 e recuperação do sucesso após remover/recriar o contentor. Configuração e métricas voltam a zero. Ainda por integrar: Compose, Kubernetes e CI/CD. O desenho abaixo continua a incluir esses comportamentos futuros.

## 1. Armazenamento e topologia

Usar a biblioteca Python `sqlite3`, sem ORM, com **uma réplica de Payment e um único processo Uvicorn**. Não executar múltiplos workers nem processos de desenvolvimento sobre a mesma base enquanto o serviço estiver ativo. O bloqueio por compra descrito abaixo é local a esse processo.

| Configuração | Decisão |
|---|---|
| Variável de ambiente | `PAYMENT_DATABASE_PATH` |
| Valor local por omissão | `data/payments.db`, relativo à diretoria de trabalho do serviço |
| Caminho em contentor | `/var/lib/payment/payments.db` |
| Diretório persistente | `/var/lib/payment` completo, incluindo ficheiros auxiliares SQLite |
| Kubernetes | Uma réplica, um worker, estratégia `Recreate`, PVC `ReadWriteOnce` |
| Compose | Um contentor Payment com volume nomeado para o diretório persistente |

O volume e os manifests são responsabilidade da Pessoa 3. A implementação deve criar o diretório necessário e inicializar o esquema antes de aceitar pedidos. Se não conseguir abrir/configurar a base ou criar o esquema, o serviço não arranca. Não recorrer silenciosamente a memória ou a outra base vazia.

## 2. Modelo de dados

Guardar duas tabelas: a associação permanente entre compra e montante e o histórico das tentativas concluídas.

```sql
CREATE TABLE IF NOT EXISTS payment_orders (
    order_id TEXT PRIMARY KEY NOT NULL,
    amount TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS payment_attempts (
    id TEXT PRIMARY KEY NOT NULL,
    order_id TEXT NOT NULL REFERENCES payment_orders(order_id),
    status TEXT NOT NULL CHECK (status IN ('SUCCESS', 'FAILED')),
    processed_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS payment_one_success_per_order
    ON payment_attempts(order_id)
    WHERE status = 'SUCCESS';

CREATE INDEX IF NOT EXISTS payment_attempts_by_order
    ON payment_attempts(order_id);
```

O índice único parcial permite várias tentativas `FAILED`, mas no máximo uma `SUCCESS` por compra. É uma proteção adicional da base, não um substituto da coordenação antes do processamento. [Índices parciais SQLite](https://www.sqlite.org/partialindex.html)

Guardar UUIDs em formato canónico, montantes como strings decimais positivas com duas casas e timestamps UTC terminados em `Z`, conforme o contrato. Validar o montante na aplicação e usar `Decimal`, sem float. Construir a resposta Payment juntando a tentativa à associação de montante; não duplicar `amount` no histórico.

O montante fica fixado no primeiro pedido válido cuja associação seja persistida. Não atualizar montantes, substituir tentativas nem eliminar automaticamente associações ou histórico nesta fase. Não usar o padrão de atualização de estados de Order para sobrescrever tentativas de Payment.

## 3. Ligações e transações

- Inicializar `journal_mode=WAL` no arranque e verificar que foi aplicado.
- Em cada ligação, configurar `foreign_keys=ON`, `synchronous=NORMAL` e timeout de espera de cinco segundos.
- Usar `BEGIN IMMEDIATE` nas operações de escrita, com commit explícito em sucesso e rollback em erro.
- Serializar as escritas do processo com um `threading.Lock` antes do `BEGIN IMMEDIATE`: com 20 escritores em simultâneo (limite de checkouts por evento no Order) o *busy handler* do SQLite não é justo e um pedido chegou a esperar 3 s, abrindo o circuit breaker (limite de 2 s). Medido com 1000 pagamentos e 20 em simultâneo: pior caso de 3,0 s para 0,33 s e débito de 64 para 110 pagamentos/s. O lock só cobre um processo (Payment corre com um worker).
- Criar e fechar cada ligação na thread que executa a operação. Não partilhar ligações entre threads nem desativar a sua proteção de thread.
- Executar as operações SQLite através de tarefas em threads, fora do event loop. Usar queries parametrizadas.
- Manter todas as transações curtas. Não executar atrasos artificiais, esperas por locks ou simulação de pagamento dentro de uma transação.

SQLite continua a serializar escritas; WAL não permite vários escritores simultâneos. Com `synchronous=FULL` em WAL, cada commit inclui sincronização adicional do WAL; passou-se a `NORMAL` porque limitava o Payment a ~35 pedidos/s (com `NORMAL` aguenta 100/s). [Configuração SQLite](https://www.sqlite.org/pragma.html)

## 4. Processamento de um pedido

1. Validar integralmente o pedido. Dados inválidos devolvem `422` sem escrita.
2. Adquirir um `asyncio.Lock` por `order_id` canónico, mantendo-o até terminar a operação e qualquer escrita iniciada.
3. Numa transação curta, consultar a associação existente. Se não existir, inserir e fazer commit; se o montante divergir, terminar sem alterações e devolver `409`. Usar inserção que não substitua uma associação existente.
4. Procurar um sucesso anterior. Se existir, devolver com `200` os mesmos cinco campos guardados. Não gerar novo identificador nem reaplicar falhas/atrasos.
5. Sem sucesso anterior, capturar o snapshot, decidir SUCCESS/FAILED e aguardar o atraso positivo de forma assíncrona fora de qualquer transação, mantendo apenas o lock da compra.
6. Ao terminar a simulação, gerar o UUID e definir `processed_at` e inserir a tentativa final `SUCCESS` ou `FAILED` numa transação curta.
7. Apenas após commit confirmado devolver `201/SUCCESS` ou `500/FAILED`.
8. Libertar o lock e a referência ao seu registo, incluindo nos percursos de erro/cancelamento.

Pedidos com o mesmo `order_id` aguardam o mesmo lock. Depois da espera, reavaliam associação e sucesso. Após uma falha podem processar nova tentativa; após sucesso devolvem sempre o resultado original. Montantes concorrentes diferentes não podem substituir a associação do primeiro pedido persistido.

Compras diferentes usam locks diferentes. Um atraso de dez segundos numa compra não mantém um lock global nem uma transação aberta que impeça as restantes de progredir.

Manter um registo de locks com contagem de detentores e pedidos à espera. Incrementar a referência antes de aguardar o lock e decrementá-la em `finally`, mesmo se a espera for cancelada. Executar alterações do registo sem await, exclusivamente no mesmo event loop, tornando-as indivisíveis entre coroutines; remover uma entrada apenas quando a contagem chega a zero, sem deixar um segundo lock nascer para uma compra ainda em utilização.

Se uma coroutine for cancelada durante uma operação SQLite já enviada para uma thread, aguardar essa tarefa terminar antes de libertar o lock por compra; depois propagar o cancelamento. Não confiar apenas no cancelamento da espera, pois isso não interrompe a escrita da thread. Se o cancelamento ocorrer durante o atraso, antes da escrita final, não inventar uma tentativa concluída.

## 5. Durabilidade, falhas e reinício

O commit de `SUCCESS` é o ponto de conclusão da cobrança simulada. Não existe efeito externo de cobrança antes desse commit. Esta premissa permite repetir uma operação interrompida sem duplicar um pagamento real.

| Momento da interrupção | Estado recuperável e comportamento |
|---|---|
| Antes do commit da associação | Sem associação persistida; repetição pode iniciar normalmente. |
| Após associação, antes da tentativa final | Montante fixado, sem resultado final; repetição pode processar nova tentativa. |
| Durante a escrita de uma tentativa | Transação mantém atomicidade; consultar a base na repetição para saber o resultado persistido. |
| Após commit de `FAILED` | Preservar a tentativa e permitir nova tentativa com novo UUID. |
| Após commit de `SUCCESS`, antes da resposta | Repetição devolve o sucesso original com `200`. |

Guardar apenas tentativas concluídas: não adicionar `PENDING` ao modelo público nem converter interrupções em `FAILED` fictícios. Uma falha técnica não é uma falha simulada de pagamento.

Em erro de abertura/escrita/commit ou timeout de bloqueio SQLite, devolver erro técnico `500`, sem garantir um corpo Payment. Não confirmar sucesso, apagar a associação ou alterar o montante para contornar o problema. Uma repetição deve voltar a consultar o estado persistido.

Uma violação inesperada do índice único de sucesso deve fazer rollback, registar o incidente e devolver erro técnico `500`, sem substituir o sucesso existente. A tentativa seguinte recupera o sucesso guardado.

Reinícios preservam idempotência enquanto o mesmo volume e os seus dados forem mantidos. Configurar falhas ou restaurar o funcionamento normal não apaga pagamentos. Não criar limpeza automática, backups ou recuperação de volume perdido nesta etapa. Não copiar apenas o ficheiro `.db` de uma base WAL ativa.

## 6. Casos de aceitação para as próximas etapas

| Cenário | Verificação futura |
|---|---|
| Sucesso e repetição | Uma tentativa `SUCCESS`; resposta repetida mantém UUID, montante e timestamp. |
| Falha e sucesso posterior | Duas tentativas com UUIDs diferentes; uma associação de montante. |
| Outro montante após falha ou sucesso | `409`; associação e histórico inalterados. |
| Pedidos simultâneos da mesma compra | Simulação não se sobrepõe; no máximo um sucesso e restantes recuperam-no. |
| Montantes diferentes em concorrência | Uma única associação; pedido divergente recebe `409`. |
| Compras diferentes com uma atrasada | A compra sem atraso pode terminar primeiro. |
| Cancelamento durante escrita em thread | Lock não é libertado antes de terminar a escrita; repetição vê estado consistente. |
| Reinício após sucesso persistido | Recuperar o mesmo sucesso sem nova cobrança. |
| Interrupção antes do resultado final | Associação preservada, nenhuma tentativa final inventada, nova tentativa permitida. |
| Erro de escrita ou base bloqueada | Sem sucesso HTTP antes do commit e sem fallback para memória. |
| Segunda inserção `SUCCESS` para a mesma compra | Índice único rejeita a inserção. |
| Estado inválido ou tentativa sem compra associada | CHECK ou chave estrangeira rejeita a inserção. |
| Pedido inválido | Nenhuma associação ou tentativa criada. |

Os testes de persistência implementados usam ficheiros SQLite temporários, permitindo reabrir a base. Os casos já verificados estão identificados no início deste documento; testes concorrentes e de cancelamentos foram implementados na etapa 6, sincronizando tarefas e threads com eventos, sem sleeps aleatórios. Falhas configuráveis e atrasos implementados nas etapas 8–9, com testes controlados de cancelamento e reposição.

## 7. Limites e próximos passos

Esta proposta aplica-se a um simulador, uma réplica e um processo. Várias réplicas, workers ou um fornecedor real de pagamentos exigem rever coordenação, persistência e recuperação; um índice único, por si só, não impede duas cobranças externas antes da escrita.

Alinhar semântica de retries com a Pessoa 1 e volume/topologia com a Pessoa 3. Etapas 3–12 concluídas localmente. GET /metrics expõe payment_requests_total por http_status, isolado por aplicação e sem persistência; não altera o esquema ou consulta SQLite no scraping. Histograma payment_processing_duration_seconds implementado na etapa 11 no middleware, sem alterar o fluxo de pagamentos/persistência. Inclui espera pelo lock e atraso até aos headers. Os 99 testes e Uvicorn real passaram. Dockerfile e .dockerignore criados, imagem ticketmei-payment:local validada healthy com Python 3.13.18 e persistência num volume novo. Recursos de teste removidos e imagem mantida. Próxima etapa: 13, integração com Order. Order, Compose, Kubernetes e CI/CD não foram alterados nesta implementação.

Documento preparado com apoio de OpenAI Codex na definição e revisão da persistência, concorrência, recuperação e cenários de aceitação.
