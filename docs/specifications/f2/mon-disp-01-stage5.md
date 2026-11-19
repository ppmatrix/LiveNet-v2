# MON-DISP-01 — Etapa 5: scheduler e executor Monitoring isolados

Data: 2026-11-19 UTC. Fase F2; não declara F1 concluída.
Contrato: [MON-DISP-01](mon-disp-01.md), entregas
[Etapa 2](mon-disp-01-stage2.md), [Etapa 3](mon-disp-01-stage3.md) e
[Etapa 4](mon-disp-01-stage4.md), preservadas.
Baseline Git: `d399a90f8ba9e0bea740f6a3c59c36e3980223bb`; patch Etapa 4 preservado,
sem commit adicional ou push. Nenhuma ativação operacional autorizada.

## Interfaces e fronteira

| Interface | Responsabilidade |
| --- | --- |
| `scripts/livenet monitor-serve --config <ficheiro-privado-do-worker>` | processo explícito separado; não usa Settings do HTTPS nem cria app Flask |
| `installation.monitoring.MonitorSettings` | configuração privada exclusiva, SID/role/revisões fixados antes de escrever |
| `Scheduler.start()` | eleição, registo novo, confirmação independente, verificação inicial; não reclama ocorrências |
| `Scheduler.tick()` | heartbeat, relógio, recolha de futures e seleção limitada de checks devidos |
| `Scheduler.signal_stop()` | apenas flag segura para handler; nunca obtém locks |
| `Scheduler.request_stop()/close()` | fencing cooperativo, drenagem local, confirmação de fecho da instância |
| `Scheduler.run()` | ciclo explícito com espera Event e encerramento; nenhum arranque por importação |
| `Executor.execute(permit)` | direito transitório T1/T2/T3 existente; sem API de probe manual |
| `MonitoringSocket` | um connect_ex IPv4 não bloqueante, sem payload/DNS/banners/retries |

O comando só é reconhecido quando explicitamente invocado. Serve/HTTPS,
create_standard_app, routes e factories não criam Scheduler. A configuração
operacional anterior não é lida ou modificada nesta entrega. Não há systemd,
reloader, migração automática, Redis/Celery, API ou UI Monitoring.

## Configuração e privilégios

Novo contrato de configuração privada independente, versão 1:

- environment DEV/STAGING/PROD; as duas últimas exigem verify-full para PostgreSQL.
- database: host, port, name, system_identifier obrigatório, sslmode e ca_file.
- worker_role fixado a livenet_monitoring_worker; password_file absoluto fora do
  repositório, lido com as verificações privadas existentes.
- host_id UUID estável, fornecido e fixado administrativamente, nunca inferido de
  IP/CIDR. Configuração sem referências a credenciais admin, migrator ou runtime.

Não foi criado qualquer ficheiro de configuração/credencial operacional. O papel
preparado permanece NOLOGIN até uma autorização operacional distinta. O comando
não concede LOGIN nem privilégios; sem dependências prontas falha fechado.

Cada conexão usa NullPool, parâmetros ocultos, connect_timeout 5 s, statement
5 s, lock 1 s, idle transaction 5 s e parâmetros TCP de deteção de falha de ligação
PostgreSQL. Ambiente libpq inesperado é recusado. Antes de devolver a conexão:
confirmar database/SID, papel efetivo, ausência de ownership/memberships/poderes
DDL globais, Application d003 e Security b12c. Nenhum fallback de credenciais.

storage_identity é SECURITY DEFINER com search_path pg_catalog e apenas EXECUTE
para worker. O owner técnico NOLOGIN network recebe EXECUTE específico em
pg_control_system e SELECT nos dois ledgers para devolver SID/revisões; o worker
não recebe acesso direto a essa função de catálogo, pg_monitor ou credenciais.
A extensão é só ao SQL/grants preparados; nada foi aplicado no DEV.

## Liderança, agendamento e reinício

Um lock PostgreSQL de sessão Monitoring, chave 701030114, distinto do Discovery.
A instância regista UUID novo, host/boot/PID/start_ticks e identidade do backend;
epoch nunca é reutilizado. Registo COMMIT incerto ou confirmação independente
falhada não publica controlador READY. Uma instância anterior por resolver impede
nova liderança operacional, mesmo que o lock da sessão anterior desapareça.

O scheduler consulta somente checks explicitamente habilitados, versões correntes,
recursos ativos, IPv4 temporalmente válidos e barreiras abertas. O controlador
continua a revalidar tudo em T1/T2: a seleção não concede autorização de rede.
Uma associação encerrada não é reassociada automaticamente nem altera histórico.

scheduler_snapshot devolve UTC PostgreSQL e até dez checks devidos, ordenados por
next_due_at/UUID, excluindo runs ativos. O pool tem dez threads e nunca recebe mais
tarefas que os lugares locais disponíveis. Não existe fila de intervalos perdidos.
claim_occurrence mantém o contrato: uma ocorrência corrente, next_due_at futuro,
sequência monotónica e skip explícito sem evidência TCP se faltar capacidade.
O limite físico combinado continua a ser o PostgreSQL comum, não o tamanho do pool.

Defaults 60 s e 3000 ms; intervalo mínimo 30 s, timeout máximo 10000 ms. Primeira
ocorrência um intervalo após habilitação. Atraso/reinício não produz catch-up,
replay, retomada de run interrompido ou permissões reconstruídas de SELECT.

Heartbeat a cada tick (poll predefinido 250 ms) e antes de cada claim, além das
verificações no controlador. Regressão de UTC/monotónico, âncora/slot no futuro,
PostgreSQL indisponível, pausa ou liderança incerta produzem BLOCKED. Resultado
clock_uncertain também bloqueia o executor/scheduler após preservar evidência.
Não há sincronização de relógios nem tentativa de reparar timestamps.

## Executor, TCP e T1/T2/T3

T1 confirmado independentemente cria um Permit opaco local. Executor não aceita
run/operation IDs como substitutos. T2 CAS é confirmado e revalidado antes do
socket. A perda de resposta em T1/T2 invalida definitivamente a tentativa local;
nenhum connect ocorre por reconstrução/repetição.

MonitoringSocket abre no máximo um socket, em modo não bloqueante, e chama
connect_ex uma única vez. Polling de até 50 ms respeita o deadline monotónico
absoluto e cancelamento. Writable tardio não é sucesso. Socket fecha em finally
no controlador; nenhum resultado/capacidade é confirmado antes do fecho físico.

| Resultado | Classificação | Evidência elegível |
| --- | --- | --- |
| connect estabelecido | connected | sucesso |
| ECONNREFUSED | refused | falha |
| prazo/ETIMEDOUT | timeout | falha |
| rede classificada, incluindo unreachable/reset/aborted | network_error | falha |
| permissões/recursos/endereço local | local_error | não |
| errno desconhecido/ausente | unclassified_error | não |
| cancelamento/capacidade | run interrompido/skip; sem resultado TCP inventado | não |

Cancelamento confirmado com socket fechado termina como interrupção/gap, sem T3
TCP nem alterar disponibilidade. Falha de fecho/factory/persistência mantém a
reserva por resolver. O controlador já impede reutilização de Permit e confirma
T3 independentemente. COMMIT T3 incerto não repete probe; guarda UUID/payload
original para resolução explícita e idempotente, não um retry de rede.

## Estado e história

A consolidação SQL existente é reutilizada, sem um segundo reducer Python:
UNKNOWN inicial; 3 falhas elegíveis para DOWN, 2 sucessos para UP. Evidência
oposta reinicia o contador contrário; inelegível/lacuna reinicia ambos, preservando
estado confirmado. Transição só quando muda confirmed_state. Watermark só avança;
resultado tardio/revisão/geração antiga fica como evidência sem regressão.

Freshness é derivada: stale após 3 × intervalo sem observação elegível, conservando
último estado. Erro local não renova freshness. Não há transição STALE persistida,
limpeza automática de retenção, inferência de identidade ou alteração de
Resource.row_version por recolha/consolidação. Retenção nominal continua 30 dias.

## Encerramento e recuperação

SIGINT/SIGTERM apenas escrevem uma flag; fencing/drenagem decorrem no ciclo
principal, evitando deadlock por reentrada em locks a partir do handler. Os
handlers anteriores são repostos ao sair. O ciclo deixa de reclamar trabalho,
cancela cooperativamente e aguarda futures até 30 s por defeito. Transações de
drenagem continuam com budgets SQL próprios. Não envia sinais a outros processos.

Paragem normal drena permissões/handles locais e só depois chama retire_instance.
A função exige zero operações ativas/incertas dessa instância e liderança válida;
confirmação independente antecede fechar a sessão de eleição. Outros domínios e
reservas de terceiros não são alterados. Admissão/T2 repetem a validação de
liderança sob o lock global para impedir publicação após retirement concorrente.

Erro de background, COMMIT desconhecido ou prova insuficiente produz saída 78 e
preserva instância/reservas para recuperação administrativa; não anuncia STOPPED.
Não há retry automático, TTL ou takeover. Recuperação usa os mecanismos existentes
com identidade física/OS e PostgreSQL; nunca replay. Depois de encerramento limpo,
um processo novo pode eleger-se e executar apenas novas ocorrências devidas.

## Ficheiros desta etapa

Criados:

- backend/app/monitoring/tcp.py
- backend/app/monitoring/worker.py
- backend/installation/monitoring.py
- backend/tests/test_monitoring_worker.py
- backend/tests/test_monitoring_command.py
- docs/specifications/f2/mon-disp-01-stage5.md

Complementados:

- backend/installation/__main__.py — comando independente explícito.
- backend/app/network_control/controller.py — cancelamento sem medição TCP.
- backend/app/network_control/store.py — snapshot e retirement delimitados.
- backend/installation/sql/mon_disp_01_v1_functions.sql — funções/validação final.
- backend/installation/monitoring_storage.py — grants mínimos preparados.

As quatro últimas extensões partilham ficheiros já modificados pela Etapa 4;
as alterações anteriores são preservadas, sem novo commit ou push.

## Validação isolada e limites

PG16 descartável via Unix socket, listen_addresses vazio, fsync ligado, SID e
data_directory distintos do DEV verificados. Paragem só após confirmar PID e
data_directory do recurso temporário. Sem leitura da configuração DEV. Todos os
sockets TCP de testes são simulados e a guarda existente proíbe deteção real.

Os testes cobrem eleição única, habilitação/defaults, primeiro intervalo, atraso
sem backlog, startup sem probes, falhas PG/COMMIT, capacidade global/endpoint,
pool local 10 sem 11.ª tarefa enfileirada, cancelamento, close falhado, clocks,
classificação, 3/2, resets, freshness, duplicado e Resource.row_version. São
reutilizadas as provas PostgreSQL existentes de watermark/lacunas/resultados
fora de ordem e C1/C2, além das regressões Discovery C-E e INV-ID-01.

Resultado final: **213 passed**, em 133,27 s, sem warnings, na ronda dirigida:

- backend/tests/test_monitoring_worker.py
- backend/tests/test_monitoring_command.py
- backend/tests/test_monitoring_storage.py
- backend/tests/test_network_controller.py
- backend/tests/test_discovery_controlled.py
- backend/tests/test_discovery_postgres_lifecycle.py
- backend/tests/test_inventory_identifiers.py

Não foi repetida a suite completa do produto. O fixture de múltiplos identificadores
teve uma expressão composta SQL corrigida antes da ronda final; não implicou
qualquer correção de dados operacionais. Verificados sintaxe Python, whitespace,
referências documentais, index vazio e refs Git preservados. Worktree conjunto das
Etapas 4/5: sete ficheiros tracked modificados e nove novos, sem commit adicional.
Continuam preparadas d003/b12c, com SQL/grants complementados e sem nova revisão
Alembic; nenhuma destas alterações foi aplicada no DEV.

Limites: não houve TCP real nem prova de falhas reais do kernel/rede PostgreSQL.
Adapters não cooperativos podem prolongar a vida das threads/interpretador; o
timeout nunca autoriza libertar reservas nem mata owners. O ambiente operacional
exige relógios coerentes e política de supervisão posterior. Nenhuma supervisão
é instalada aqui. Ativação Monitoring depende do cutover Discovery para o mesmo
controlador (ou bloqueio operacional das suas admissões); o percurso legado não
participa no orçamento combinado. Nada nesta etapa autoriza esse cutover.

## Proposta Etapa 6 — não iniciada

API REST subordinada a UUID de recurso, monitoring_reader/editor/operator sem
herança implícita, scopes Inventory, CSRF/origem, auditoria e paginação. Criação/
edição não habilita; apenas operator habilita/desabilita. Secção Disponibilidade
no detalhe Inventory, usando estado/freshness/histórico existentes, sem endpoint
de probe manual, dashboard global, alertas ou notificações. Testes de autorização,
concorrência/idempotência e UI exclusivamente isolados. Exige autorização própria.
