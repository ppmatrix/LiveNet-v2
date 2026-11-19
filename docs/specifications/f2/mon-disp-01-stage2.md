# MON-DISP-01 — Etapa 2: persistência isolada

Data: 2026-11-19 UTC. Baseline Git: `a933648efc546259a5ae276b9e43c9da156d9d62`.
Estado: implementação e validação isoladas; **não autoriza aplicação no DEV**.
Contrato de referência: [MON-DISP-01](mon-disp-01.md), preservado sem alteração.
O incremento pertence a F2; não declara F1 concluída.

## 1. Entrega e fronteira

Foram acrescentados modelos SQLAlchemy nos módulos `app.monitoring` e
`app.network_control`, SQL versionado e funções de persistência. Estes módulos
não são importados pela factory operacional. Não há scheduler, executor, API,
probe, serviço ou alteração dos workers Discovery existentes.

Application `d003a01a7230` sucede a `d002a01a7230`; Security `b12c01a7230`
sucede a `b12b01a7230`. A segunda revisão reside numa localização Alembic opt-in
(`backend/installation/security_versions`), preservando o head histórico da
cadeia Security padrão. Os targets padrão do instalador continuam d002/b12b.

`installation.monitoring_storage` oferece funções administrativas explícitas:

- `prepare_storage(settings)`: schemas e três papéis técnicos NOLOGIN, sem
  credenciais nem habilitação do worker.
- `migrate_storage(settings)`: duas cadeias na mesma transação, identidade
  PostgreSQL fixada, lock e journal do instalador; confirmação independente.
- `configure_storage_privileges(settings)`: owners, bindings e grants delimitados;
  exige controlador pausado. Não chama o grant-runtime genérico.
- `reconcile_storage(settings)`: resolve journal de migration incerta após
  confirmar ausência da sessão original; nunca repete DDL ou inicia rede.

Não são comandos de ativação. Após estas revisões, reconciliação deve usar o
helper opt-in, que conhece ambos os novos targets, e não o reconciliador legado.
Preparação, migration e grants são passos distintos: falha intermédia bloqueia
uso e exige inspeção administrativa. A migration não concede EXECUTE a PUBLIC.
Downgrade automático é recusado para preservar histórico e atribuições RBAC.

## 2. Modelo físico entregue

| Schema | Tabelas | Garantias principais |
| --- | --- | --- |
| monitoring | checks, check_versions | UUID permanente, configuração imutável, referência composta recurso/identificador e revisão corrente |
| monitoring | schedule, runs | sequência monotónica, ocorrência única, um run ativo por check, sem acumular intervalos perdidos |
| monitoring | results, states, transitions | resultado idempotente e imutável, contexto causal composto, watermark monotónico, histerese e transição atómicas |
| monitoring | command_receipts | idempotência por ator/pedido, hash do comando, resposta e evento causal |
| network_control | control, instances | pausa inicial, bindings explícitos, allowlist, identidade de processo/sessão/época |
| network_control | operations | slot 1..10 e endpoint únicos enquanto reserved/in_flight/uncertain; estado incerto não expira por TTL |
| network_control | identifier_barriers | intenção C1, geração e conclusão C2 duráveis |
| network_control | recovery_receipts | plano de recuperação idempotente e prova administrativa preservada |

DDL congelado em `backend/installation/sql/mon_disp_01_v1_schema.sql`; migrations
não regeneram versões históricas a partir do ORM corrente. Teste compara tipos,
colunas e nulabilidade com os modelos.

A única extensão estrutural à identidade Inventory é UNIQUE `(id,resource_id)`
para FKs compostas. Identificadores já encerrados recebem metadados de barreira
closed com a data persistida; não são reescritos. Triggers impedem mudança de
identidade referenciada, regressão de sequências, mutação de evidência imutável
e encerramento direto que contorne C2. Não há DELETE, limpeza de retenção ou
alteração de observações e decisões Discovery.

## 3. Funções e protocolo persistido

Os nomes abaixo são interfaces PostgreSQL; os argumentos completos e os tipos
estão no SQL versionado `mon_disp_01_v1_functions.sql`.

| Interface | Fronteira implementada |
| --- | --- |
| monitoring.create_check / edit_check / set_enabled | CAS, configuração, RBAC explícito, recibo e auditoria transacionais; criar/editar nunca habilita |
| monitoring.claim_occurrence | T1: ocorrência atual, sequência, run e reserva na mesma transação; skips não produzem resultado TCP |
| network_control.register_instance | identidade e lease por sessão; exige lock de liderança do domínio e não aceita predecessor por resolver |
| network_control.reserve_operation | admissão serializada combinada, limite 10/1, binding de domínio e alvo autorizado |
| network_control.start_operation | T2: CAS único reserved → in_flight, valida liderança, barreira e gerações |
| network_control.close_operation / mark_uncertain | ack explícito ou retenção conservadora de capacidade; nunca rearma permissão |
| monitoring.complete_run | T3: resultado, conclusão, estado e transição atómicos; duplicado reconhecido, duplicado contraditório recusado |
| network_control.begin_identifier_close / finish_identifier_close | C1 bloqueia admissões; C2 exige ausência de reservas por resolver e encerra associação/versão/auditoria atomicamente |
| network_control.recover_abandoned | apenas admin; exige sessão antiga ausente e prova estruturada de morte física; não retoma tentativas |
| monitoring.read_state | leitura de estado conhecido com freshness derivada, sem escrever STALE |

Funções não fazem COMMIT autónomo: o chamador controla a transação. Após T1/T2
incerto, o futuro controlador não poderá publicar/reconstruir direito de connect.
T2 persistido não é uma permissão em memória. Os testes demonstram visibilidade,
rollback e CAS no PostgreSQL; a publicação/consumo transitório e a confirmação
independente do controlador serão implementados na Etapa 3.

T3 aplica connected como sucesso; refused/timeout/network_error como falhas
elegíveis; local_error/unclassified_error não confirmam DOWN. Histerese 3/2, UNKNOWN
inicial. Lacuna reinicia consecutividade; resultado com sequência menor/igual ao
watermark permanece evidência sem reaplicação. Revisão/geração antiga ou líder
obsoleto não altera o estado atual. Nunca há espera indefinida por resultado
anterior, regressão do watermark ou replay de rede.

Locks seguem barreira → endereço INV-ID → recurso/identificador → check/run/estado
→ coordenação global/operação, conforme o percurso. Recuperação de vários
identificadores agrupa e ordena as classes de locks. Colisões de advisory hash
podem reduzir concorrência, não conceder capacidade adicional. Deadlines dos
chamadores e prova OS não são fornecidos por esta camada SQL.

## 4. Privilégios

| Principal | Poderes novos |
| --- | --- |
| livenet_monitoring_functions, NOLOGIN | owner das funções Monitoring; SELECT/INSERT e UPDATE apenas nas colunas necessárias; sem DELETE/TRUNCATE |
| livenet_network_functions, NOLOGIN | owner das funções Network; coordenação, colunas delimitadas de Inventory, INSERT audit, leitura mínima de utilizador/papéis e jobs |
| runtime HTTPS/Discovery existente | SELECT Monitoring e EXECUTE apenas nas interfaces de configuração, leitura e coordenação Discovery/C1/C2; sem DML direto nas novas tabelas |
| livenet_monitoring_worker, NOLOGIN | leitura operacional delimitada e EXECUTE reclamação/início/conclusão; sem configurar checks, habilitar ou recuperar administrativamente |
| admin existente | recuperação explícita; preparação e instalação sob autorização separada |
| PUBLIC | sem EXECUTE nas funções novas, sem acesso aos schemas novos |

Funções privilegiadas têm `search_path=pg_catalog`, referências qualificadas e
SQL estático. Nenhum owner técnico recebe login, associação a outro papel,
BYPASSRLS, privilégio global de estatísticas, grant option ou acesso a hashes de
passwords. O invoker de registo lê a identidade da sua própria sessão; leases
adicionais individualizam a instância sem alargar `pg_read_all_stats`.

Security amplia somente a CHECK dos papéis para permitir monitoring_reader,
monitoring_editor e monitoring_operator, sem atribuí-los. Não há herança.
Mutações SQL verificam ator ativo, papel Monitoring específico e inventory_editor
no scope global atualmente suportado. O worker não recebe acesso às sessões ou
credenciais dos utilizadores. Decodificação dos novos papéis, filtragem de scopes
na leitura, RBAC HTTP, CSRF e UI permanecem para a etapa API, não expostos agora.
As funções assumem o runtime autenticado como fronteira confiável do ator.

## 5. Validação executada

`backend/tests/test_monitoring_storage.py` inicia um cluster PG16 novo por
`initdb`, `fsync=on`, socket Unix privado, `listen_addresses=''`. Confirma SID
diferente do DEV, data_directory e ausência de listener TCP antes dos fixtures.
Não lê configuração privada operacional. Usa bases e papéis descartáveis; o
worker recebe LOGIN apenas nesse cluster para testar session_user real.
Finalmente confirma PID/data_directory antes de parar exclusivamente o cluster
temporário. A guarda de testes proíbe sockets de deteção.

Resultados:

- Ronda de compatibilidade: **127 passed**, incluindo o módulo novo e os testes
  existentes de security migration, standard installation, identificadores
  Inventory e ciclo PostgreSQL Discovery.
- Após restringir adicionalmente UPDATEs por coluna: **33 passed** no módulo
  novo, em 22,08 s. É uma repetição dirigida; não somar as duas rondas como casos
  distintos. Não se repetiu a suite completa do produto.

Cobertura real PostgreSQL:

| Grupo | Evidência |
| --- | --- |
| PG-01..06 | ambas as cadeias, FK composta, índices parciais, imutabilidade, constraints, ACL/owners e recusa de DML não autorizado |
| Capacidade | 20 pedidos com 8 clientes concorrentes admitem exatamente 10; corrida pelo mesmo endpoint admite 1; domínios partilham orçamento; incerto continua ocupado |
| T1/T2/T3 | visibilidade antes/depois COMMIT, rollback sem avanço de agenda, resposta perdida simulada, CAS único, T3 idempotente sem rearmar operação |
| Migration incerta | falha real entre cadeias faz rollback; COMMIT real seguido de erro injetado mantém journal UNKNOWN; reconciliação independente sem repetir DDL |
| C1/C2 | C1 não confirmado bloqueia T1 concorrente; após COMMIT recusa; T2 anterior e perda da sessão não dispensam ack; UPDATE legado não contorna C2 |
| Redução | 3/2, erros locais, freshness derivada, lacuna, resultado tardio, geração/revisão antiga e contexto causal inválido |
| Recuperação | líder vivo não recuperável, morte simulada exige prova estruturada, plano repetido seguro, vários identificadores do mesmo recurso |
| Compatibilidade | dados históricos, auditoria e decisões preservados; filtro Discovery INV-ID mantido; targets padrão e metadados Security históricos preservados |

O caso fora de ordem injeta uma evidência histórica de persistência: não afirma
que foram autorizados dois probes simultâneos para o mesmo check. As provas de
fecho/morte são simuladas; nenhum probe foi executado.

## 6. Limites e passagem à Etapa 3

Esta entrega **não está pronta para ativação operacional isoladamente**:

1. SQL não observa sockets nem morte de processos. close_operation/complete_run
   aceitam a atestação do executor confiado; recover_abandoned valida forma e
   identidade da prova, mas exige verificador OS futuro. Sessão PostgreSQL morta
   não é prova física; PID reutilizado provoca bloqueio conservador.
2. Permissões transitórias, deadline absoluto, publicação pós-COMMIT, confirmação
   independente e cancelamento local são responsabilidade da Etapa 3.
3. Discovery C-E continua sem alterações e ainda não chama o controlador comum.
   Antes do cutover, é obrigatório adaptar cada tentativa sem enfraquecer journal,
   autorização ou filtro INV-ID. Não executar os dois mecanismos sem esse cutover.
4. A proteção diferida C2 faz falhar o encerramento legado após d003 sem adaptador
   C1/C2. É falha segura, não compatibilidade operacional completa. A futura
   ativação tem de incluir o adaptador INV-ID e rollback compatível; não basta
   aplicar estas migrations ao servidor atual.
5. Credenciais, bindings de rede/namespace, supervisão, atribuições RBAC, backup,
   runbook e rollback exigem preparação operacional posterior. Controlador fica
   pausado e worker NOLOGIN; não há limpeza automática após 30 dias.

Proposta Etapa 3, ainda não iniciada: biblioteca do controlador comum, interface
transacional com UUIDs estáveis, confirmação independente de COMMIT e direitos
transitórios não reconstruíveis; verificador OS/ack conservador; testes NC/TX/IP
com executores simulados e PostgreSQL descartável. Critério de saída: nenhum
connect simulado após T1/T2 incerto ou C2, sem libertação prematura de slots,
sem replay, mantendo as proteções C-E. Integração operacional Discovery permanece
na etapa subsequente e exige autorização própria.
