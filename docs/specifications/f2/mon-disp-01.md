# MON-DISP-01 — Disponibilidade TCP: especificação consolidada

Data: 18/11/2026, Europe/Lisbon. Fase: **F2 — Monitorização e Histórico**.
Estado: TECH-01 e clarificações aprovadas para **implementação isolada**;
Etapa 1 incorpora o contrato documental. Não autoriza ativação operacional.
Não declara F1 integralmente concluída.

Baseline verificada: `main`, `a933648efc546259a5ae276b9e43c9da156d9d62`,
worktree inicialmente limpo. Alterações posteriores legítimas não devem ser
substituídas para executar esta especificação.

## 1. Autoridade, âmbito e referências

A fonte funcional é o mandato humano MON-DISP-01/TECH-01, D-01–D-07, seguido
da clarificação humana RBAC e da aprovação das clarificações T1/T2/T3, C1/C2
e resultados fora de ordem. A autorização IMPLEMENTAÇÃO ETAPA 1 permite este
documento e os contratos verificáveis; não permite código funcional ou migrations.
Os IDs D-01–D-07 abaixo são locais a MON-DISP-01; não renumeram D-01–D-51
históricos nem reconstituem originais ausentes.

Referências existentes:

- [Baseline de fases](../f0/f0-baseline.md): F1 Inventory/Integrations/Discovery,
  F2 Monitoring/Alerts; a implementação deste incremento não encerra F2 inteira.
- [Roadmap incremental](../../roadmap/platform-roadmap.md): entrega proposta
  Monitorização e Histórico, após Discovery; não é aprovação de detalhes ausentes.
- [Modelo conceptual](../f0/data-model.md): separação de checks, execuções,
  estados e métricas; DAT-06A, PostgreSQL inicial e ausência de partição obrigatória.
- [Adenda de retenção](../f0/dr07-retention-addendum.md#checks) e
  [aceitação D1/D2/D3](../../architecture/decisions/dr09a-p4-b4-acceptance-20261030.md):
  30 dias para verificações individuais, preservando dependências e sem limpeza
  autorizada por mero decurso do prazo.
- [Modelo físico Inventory](../f0/inventory-physical-model.md) e
  [INV-ID-01](../../operations/inv-id-01.md): identidade, namespace, validade,
  auditoria, CAS e locks de identificadores.
- [Discovery C-E](../../operations/dev-stability-01-discovery.md): permissões
  transitórias, journal, liderança e recuperação conservadora.
- [Instalação padrão](../../operations/standard-installation.md) e
  [registo de decisões](../../architecture/decision-register.md).

DEV é exclusivamente progbox; STAGING/PROD são VMs Proxmox. Nenhuma interface
é publicada na Internet. Autorizar Inventory ou Discovery não autoriza por
inferência qualquer novo alvo, porta, namespace ou periodicidade Monitoring.

## 2. Decisões funcionais aprovadas

### D-01 — Método

TCP Connect para **porta explícita**. Ligação estabelecida é sucesso técnico.
`ECONNREFUSED` não é sucesso de disponibilidade do serviço. Timeout, erros de
rede e erros locais têm classificações distintas. TCP não comprova identidade
do equipamento. Não há DNS, banners, login, comandos ou payload aplicacional.

### D-02 — Execução

Scheduler/executor independente do HTTPS, coordenação PostgreSQL, **sem Redis
ou Celery neste incremento**. Liderança e recuperação seguras, sem replay de
tentativas interrompidas e sem acumulação dos intervalos perdidos.

### D-03 — Parâmetros

| Parâmetro | Contrato |
| --- | --- |
| Intervalo | Predefinido 60 s; mínimo 30 s |
| Timeout TCP | Predefinido 3 s; máximo 10 s |
| Histerese DOWN | 3 falhas elegíveis consecutivas |
| Histerese UP | 2 sucessos consecutivos |
| Estado inicial | UNKNOWN |
| Freshness | 3 × intervalo |
| Concorrência | 10 operações globais; 1 por endpoint |
| Habilitação inicial | Checks desabilitados por defeito |
| Verificações individuais | Retenção nominal de 30 dias; sem limpeza automática |

### D-04 — Coordenação de rede

Controlador comum PostgreSQL para Discovery e Monitoring; admissão atómica,
orçamento combinado 10 e exclusividade por `(namespace, IPv4, porta)`. Falha
segura, preservando integralmente C-E. Instalação de schema, importação, arranque
HTTPS ou existência de configurações não ativam operações de rede.

### D-05 — Identidade

Check com UUID permanente, associação IPv4 explícita e namespace obrigatório.
Configuração versionada. Encerramento da associação impede novas tentativas.
Reassociação só por ação explícita. Resultados antigos nunca alteram o estado
de uma configuração nova. UUID de recurso não é substituído pelo endereço.

### D-06 — Dados

Separar configuração, execuções, resultados técnicos, estado consolidado e
transições. Garantir idempotência, ordenação, integridade transacional e
recuperação segura. STALE é derivado e não elimina o último estado conhecido.
Retenção de verificações individuais: 30 dias, sem limpeza automática.

### D-07 — API/UI e clarificação RBAC

REST com RBAC, CSRF, auditoria e paginação; secção Disponibilidade no detalhe
Inventory. Sem endpoint de probe manual, dashboard global, alertas ou notificações.

Papéis distintos aprovados: `monitoring_reader`, `monitoring_editor` e
`monitoring_operator`. Permissões cumulativas conforme atribuições explícitas,
**sem herança automática entre papéis**, sempre subordinadas aos scopes Inventory.
Criar/editar não autoriza habilitar. Apenas `monitoring_operator` habilita ou
desabilita, sujeito às restantes verificações de autorização.

## 3. Invariantes verificáveis

| ID | Invariante |
| --- | --- |
| I-01 | Nenhum probe sem check habilitado, alvo autorizado e gerações atuais; ou, em Discovery, sem a autorização C-E original |
| I-02 | No máximo 10 reservas não resolvidas entre ambos os domínios e uma por endpoint |
| I-03 | Permissão transitória só publicada depois de T1 confirmado; consumida uma vez, nunca reconstruída |
| I-04 | Qualquer COMMIT incerto em T1/T2 impede o connect dessa tentativa |
| I-05 | Socket fechado e permissão inutilizável antes de terminar/libertar a reserva |
| I-06 | Depois do COMMIT C2 não pode começar ou permanecer um socket Monitoring ligado ao UUID encerrado |
| I-07 | UUID/revisão/geração/seq. do resultado determinam a sua autoridade; chegada tardia não a concede |
| I-08 | Watermark só avança; duplicados, revisões antigas e lacunas não provocam replay ou espera por resultados ausentes |
| I-09 | Estado, aplicação do resultado e transição são atómicos; estado administrativo e `Resource.row_version` não mudam por polls |
| I-10 | Reinício não retoma tentativas nem recupera intervalos perdidos; incerteza não liberta capacidade por TTL |
| I-11 | Nenhum papel Monitoring implica outro; editor nunca habilita/desabilita por efeito de edição |
| I-12 | Histórico, associações, decisões, observações e proteções Discovery/INV-ID-01 são preservados |

O orçamento abrange ligações TCP de deteção/verificação, não ligações PostgreSQL,
HTTPS ou heartbeats. Não há garantia contra administrador hostil, alteração
privilegiada fora do protocolo ou comprometimento do processo executor confiado.

## 4. Arquitetura e identidade de execução

HTTPS gere configuração/API/UI. Um comando futuro `monitor-serve` executa o
scheduler e o pool Monitoring num processo separado, sem reloader. Um líder por
instalação obtém um advisory lock próprio; usa chave determinística de domínio
distinta de `ADMISSION_KEY`/`LEADER_KEY` Discovery e dos locks INV-ID-01.

Cada instância tem UUID novo, `host_uuid`, `boot_id`, PID, `start_ticks`, backend
PostgreSQL e `backend_start`, domínio, geração de liderança e estado
`starting/ready/blocked/closed`. Nova instância nunca reutiliza a identidade de
uma anterior. Heartbeat não constitui prova de morte nem autoriza takeover.

O controlador comum é biblioteca mais funções PostgreSQL, não um novo serviço
de rede. Não expõe porta. Credenciais do worker são próprias e privadas, sem
acesso a credenciais/sessões de utilizadores. Nenhum import ou factory HTTPS
cria o worker Monitoring. O pool tem até 10 operações; o controlador comum
continua a ser a autoridade sobre o orçamento combinado.

Namespace de coordenação é um binding administrativo explícito a redes/portas
permitidas e ao ponto de observação. Discovery e Monitoring usam o mesmo binding
para o mesmo contexto de rede. Não inferir namespace de CIDR/VLAN/IP. Namespace
de coordenação Discovery não passa a ser prova de namespace das observações.
O filtro INV-ID-01 em `Repository._matches` mantém-se intacto.

## 5. Contrato físico PostgreSQL

### 5.1 Convenções e tipos

Novos schemas propostos: `monitoring` e `network_control`, PostgreSQL 16.
Nomes físicos abaixo são o contrato desta especificação, ainda sem DDL criado.
UUIDs gerados pela aplicação; timestamps `timestamptz` UTC; intervalos inteiros
em segundos e timeout inteiro em milissegundos. Sem extensão/TSDB ou partição.

Validações: porta inteira 1..65535; `interval_seconds >= 30` representável em
integer; `timeout_ms BETWEEN 1 AND 10000`; bool não é número aceite pela API.
Defaults 60/3000. Multiplicação da freshness usa bigint/duração sem overflow.
Alvo `inet` com `family=4` e `masklen=32`; namespace replica exatamente o padrão
ASCII/collation C INV-ID-01. Não aceitar endereço, recurso ou proveniência
arbitrários que contradigam a associação selecionada.

### 5.2 Tabelas Monitoring

| Tabela | Colunas/chaves principais | Constraints e escrita |
| --- | --- | --- |
| `checks` | `id UUID PK`, `resource_id FK`, `current_revision bigint`, `row_version bigint`, `enabled bool default false`, `authorization_generation bigint`, atores e datas | UUID/recurso imutáveis; versões/gerações positivas; UNIQUE `(id,resource_id)`; mutações por funções autorizadas |
| `check_versions` | PK `(check_id,revision)`, `resource_id`, `identifier_id`, `namespace`, `target_ipv4`, porta, intervalo, timeout, ator/data | Imutável; FK composta check/recurso e associação/recurso; valores validados; sem UPDATE/DELETE runtime |
| `schedule` | `check_id PK/FK`, geração, âncora UTC, `next_due_at`, `next_sequence bigint`, última ocorrência | Contador por check nunca reinicia; alterado sob lock; disabled/bloqueado não gera ocorrências |
| `runs` | `id UUID PK`, check/revisão/geração, `sequence`, `scheduled_for`, instância/epoch, estado e datas | UNIQUE `(check_id,sequence)` e `(check_id,authorization_generation,scheduled_for)`; uma execução não terminal por check |
| `results` | `id UUID PK`, `run_id UNIQUE FK`, `operation_id UNIQUE FK`, código técnico, elegibilidade, tempos/duração monotónica, decisão de aplicação | Imutável; um resultado técnico por tentativa; sem resultado TCP fictício para skips/interrupções |
| `states` | PK `(check_id,revision)`, geração aplicável, `confirmed_state`, contadores, `last_processed_sequence bigint`, último resultado aplicado/elegível e datas | UNKNOWN inicial; contadores 0..3/0..2; watermark monotónico; atualização só pelo reducer |
| `transitions` | `id UUID PK`, check/revisão, resultado causal, estados anterior/novo, data, motivo | Imutável; UNIQUE resultado causal; só mudanças reais, sem transição STALE derivada |
| `command_receipts` | PK `(actor_id,request_id)`, ação, recurso/check, hash canónico do pedido, versões resultantes, resposta delimitada, evento auditável | Imutável; mesma chave/conteúdo reconhece o efeito anterior; conteúdo diferente dá conflito |

FK `checks(id,current_revision)` → `check_versions(check_id,revision)` é
DEFERRABLE para permitir criação atómica do check e primeira versão. Não existe
reassociação do check a outro recurso: criar outro UUID. Versões antigas mantêm
a configuração que contextualiza resultados e estados históricos.

Uma nova UNIQUE `(id,resource_id)` em `inventory.resource_identifiers` permite
a FK composta, sem unicidade adicional de IP. Correspondência de namespace/IP,
tipo, validade e pertença é revalidada nas funções; um CHECK simples não pode
substituir a validação entre tabelas.

Estados de execução: `admitted`, `running`, `uncertain`, `completed`,
`interrupted`, `skipped_capacity`, `skipped_overlap`. Os três primeiros são
não terminais. Uma execução incerta não é declarada interrompida enquanto a
capacidade física correspondente continuar por resolver.

Índices: ocorrência devida em `schedule(next_due_at,check_id)`; índices parciais
de execução ativa por check; resultados por `(check_id,completed_at,id)` através
de colunas vinculadas ao run; transições por `(check_id,occurred_at,id)`;
configurações por recurso/UUID. Colunas redundantes em histórico, quando usadas
para esses índices, têm FK composta que impede divergência do run/check.

### 5.3 Tabelas do controlador

| Tabela | Contrato |
| --- | --- |
| `instances` | UUID PK; domínio, identidade OS/DB, epoch monotónico, estados/datas; sem reutilização de identidades |
| `control` | Singleton versionado, inicialmente `paused`; permite bloquear admissões comuns; sem API pública de alteração |
| `operations` | UUID PK; domínio, proprietário/epoch, referências causais, associação quando Monitoring, endpoint, slot 1..10, estado e datas |
| `identifier_barriers` | `identifier_id PK/FK`, geração, `open/closing/closed`, intenção/ator, datas e recibo da conclusão C2 |

`operations` exige exatamente um vínculo causal: run Monitoring ou job Discovery.
Monitoring exige `identifier_id`; Discovery não inventa associação de recurso.
FKs garantem vínculos válidos. Estado não terminal é `reserved/in_flight/uncertain`;
terminais são `closed/interrupted`, sempre com prova de permissão inutilizável
e ausência de socket conservado. Slot/endpoint históricos podem permanecer
gravados depois da conclusão.

Slot, domínio, endpoint e proprietário são NOT NULL; os vínculos causais usam
CHECK exclusivo por domínio. Datas de início/fim só são preenchidas nas transições
correspondentes. Estado terminal nunca volta a reservado, iniciado ou incerto;
um ack duplicado reconhece a conclusão, não volta a ocupar capacidade. Prazo UTC
persistido é diagnóstico e nunca uma autorização de libertação de slot.

Dois UNIQUE parciais usam **o mesmo predicado** não terminal:

- `slot_no`, com CHECK 1..10;
- `(namespace,target_ipv4,port)`.

Reservas incertas contam nos dois limites. Não há libertação por prazo,
heartbeat expirado ou simples perda da ligação PostgreSQL.

FKs não usam cascata destrutiva para histórico. Triggers/constraints diferidas
validam a coerência entre encerramento IPv4, barreira fechada e ausência de
operações não resolvidas. São delimitadas ao IPv4 manual e às associações
referenciadas por Monitoring; não reinterpretam outros tipos de identificador.
Linhas históricas encerradas recebem metadados de barreira coerentes na futura
migração, sem reescrever identificadores, versões Inventory ou auditoria.

### 5.4 Retenção

Verificações/resultados individuais têm prazo nominal de 30 dias após conclusão
UTC. Isso não transforma reservations, recibos, configuração, estado, transições
ou evidência incerta na mesma classe. Dependências do estado/histórico e holds
impedem futura eliminação indevida. Nenhum runtime recebe DELETE/TRUNCATE,
nenhum job de limpeza é incluído. Retenção nominal não é alegação de expurgo
implementado nem de retenção eterna aprovada.

## 6. Transações T1/T2/T3 e permissões transitórias

### 6.1 Identidade e autorização

Cada tentativa tem UUID de run, sequência do check, revisão de configuração,
geração de habilitação, instância e epoch. Cada connect tem UUID de operation.
A permissão transitória é um objeto local não serializável, vinculado a esses
valores. Não é devolvida pela API, gravada em logs ou reconstruída de SELECTs.
Só uma transição condicional `reserved → in_flight` pode consumir esse direito;
repetir a chamada ou observar a linha já iniciada não concede outro connect.

### 6.2 T1 — Reclamação, agendamento e reserva

Na mesma transação curta: validar liderança/geração e permissões persistentes;
validar barreira aberta e associação atual; reclamar a ocorrência devida;
atribuir sequência; avançar `next_due_at` para o próximo instante futuro; criar
run `admitted`; reservar slot e endpoint como `reserved`.

A reserva é serializada por advisory lock transacional comum e pelos UNIQUEs.
COMMIT reconhecido é seguido de leitura independente que confirma os vínculos,
estado e autoridade. **Só então** a permissão transitória é publicada ao executor.
Não manter locks SQL enquanto se espera por capacidade.

Sem capacidade, uma transação separada pode registar `skipped_capacity` e avançar
o agendamento. Não cria reserva, permissão ou resultado TCP; quebra a continuidade
das evidências para histerese, sem contar como falha do serviço.

### 6.3 T2 — Início durável e início físico

Consumir a permissão local uma vez, sob exclusão local. Numa transação curta,
revalidar revisão/gerações, liderança, habilitação, associação e barreira; fazer
CAS `reserved → in_flight` e marcar run `running`. Confirmar COMMIT e verificar
independentemente a persistência. Verificar cancelamento/liderança imediatamente
antes de criar o socket e executar exatamente um connect.

Não há retries do connect. Uma permissão consumida não volta ao conjunto de
disponíveis. O proprietário não pode declarar a reserva encerrada enquanto
qualquer thread/callback conservar a possibilidade de iniciar ou manter o socket.
O cancelamento local e a invalidação de permissões partilham essa exclusão.

### 6.4 T3 — Fecho, resultado e consolidação

O socket é fechado primeiro, em `finally`, e o direito local fica inutilizável.
Na transação T3: gravar resultado imutável, terminar run/reserva, decidir aplicação,
avançar watermark/contadores e criar eventual transição. Confirmar COMMIT e ler
independentemente a conclusão antes de considerar o protocolo resolvido.

Se liderança/configuração tiver mudado, conservar o resultado técnico com motivo
de não aplicação; o proprietário pode atestar fecho da sua operação antiga, mas
não ganhar novo direito de rede nem atualizar estado da geração atual.

### 6.5 COMMIT incerto e recuperação

| Fronteira | Ação obrigatória |
| --- | --- |
| T1 incerto | Não publicar permissão; ler por UUID. Run/reserva existentes terminam sem probe após prova segura; ocorrência ausente não é recriada para recuperar o intervalo |
| T2 incerto | Invalidar irrevogavelmente o direito local; não fazer connect, mesmo encontrando `in_flight` depois |
| T3 incerto | Nunca repetir probe; reconhecer idempotentemente conclusão existente, ou manter reserva ocupada até resolver o estado |
| Processo termina | Nova instância não reconstrói direitos; recuperação sem rede exige prova da identidade/morte e ausência de sessões antigas incompatíveis |
| Proprietário desconhecido | Bloquear; timeout/heartbeat não demonstram ausência de sockets ou direitos |

Um proprietário vivo pode atestar `no_socket_created` depois de inutilizar todas
as permissões locais, ou `socket_closed` depois do fecho efetivo. Um proprietário
morto tem de ser demonstrado por host/boot/PID/start_ticks e estado DB relevante.
Sem prova, não libertar slot ou endpoint. Recuperação não é retry de probe.

## 7. Scheduler, liderança e fencing

Primeira ocorrência: um intervalo após habilitação explícita. A âncora é essa
habilitação; quando há atraso, selecionar apenas a ocorrência corrente e colocar
`next_due_at` na primeira fronteira futura. Não materializar backlog de intervalos
passados, não executar dois runs ativos do mesmo check, não repetir skips.

UTC PostgreSQL serve o agendamento e histórico; relógio monotónico serve duração
e deadline absoluto local de I/O. Cada connect termina até ao timeout configurado,
sem reinício do prazo. Heartbeat/guard verifica liderança antes de cada novo início.
Regressão temporal detetada bloqueia agendamento; não fabricar timestamps/freshness.

Perda de liderança impede reclamações/inícios, sinaliza cancelamento e mantém
reservas incertas ocupadas. Epoch antigo não aplica estado atual. Não existe
takeover automático de tentativa ou intervalos anteriores. Um check habilitado
autoriza novas ocorrências futuras sob a política atual, não continuação da antiga.
Estado inicial do executor é STARTING; passa a READY só depois das verificações
de liderança, controlador, proprietários e evidências. Incerteza produz BLOCKED.

## 8. Barreira IPv4 e linearização C1/C2

### 8.1 Escopo e criação da barreira

A garantia abrange Monitoring ligado ao UUID da associação; não é bloqueio global
do IP nem revogação de Discovery independente. Qualquer T1/T2 e encerramento usa
a mesma barreira. A criação inicial da linha é serializada por lock determinístico
do UUID da associação, incluindo o caso em que a linha ainda não existe.

### 8.2 C1 — Intenção durável

Transação curta: validar identidade, scope/versão e condições INV-ID-01; bloquear
a barreira; persistir `closing` com geração/intenção/ator; auditar intenção.
Após COMMIT, novas reservas e inícios duráveis desse UUID são recusados.
**Ainda não** alterar `valid_until`, `Resource.row_version` ou afirmar encerramento.

### 8.3 Drenagem fora da transação

Identificar todas as reservas da associação em `reserved/in_flight/uncertain`.
Invalidar permissões não usadas e obter de cada proprietário prova de ausência
de capacidade física restante. Uma tentativa entre T2 e connect também ocupa a
reserva e impede C2. Mesmo que perca a sessão PostgreSQL, não se presume terminada.

Não há waits por proprietários enquanto se conservam locks SQL. O pedido HTTP
tem orçamento finito; não espera indefinidamente por uma prova impossível.

### 8.4 C2 — Encerramento definitivo

Nova transação: bloquear barreira; confirmar zero reservas não resolvidas;
revalidar scope/versão; encerrar a associação, incrementar versão do recurso e
inserir auditoria final INV-ID-01 atomicamente; marcar barreira `closed`.

**Ponto de linearização: COMMIT C2.** Nesse instante, a associação está encerrada,
a barreira impede novas admissões/inícios e nenhum proprietário anterior conserva
capacidade de iniciar ou manter socket Monitoring dessa associação. Não basta
verificar `valid_until` imediatamente antes do connect.

Sem drenagem demonstrável: `503 operation_busy`, sem sucesso de encerramento.
A associação permanece temporalmente aberta e a admissão bloqueada; GET acrescenta
`network_admission: closing` sem mudar os estados temporais `active/closed` INV-ID.
Versão desatualizada continua a dar 409; uma repetição autorizada pode concluir
C2 com a versão atual, sem duplicar o encerramento/auditoria final. Não há rollback
automático da intenção por timeout. Recuperação/continuação é explícita, auditável
e sem probes. Uma associação já encerrada mantém a idempotência existente.

### 8.5 Ordem global de locks

`barreira → lock INV-ID de endereço → recurso → associação → check → schedule
→ run → state → lock comum de admissão → operation`.

Quando há várias chaves da mesma classe, ordená-las canonicamente. Leituras
preliminares para descobrir chaves são não bloqueantes; revalidar após adquirir
locks. Não adquirir objetos anteriores a partir de um objeto posterior. Triggers
de proteção não introduzem uma ordem inversa. Não manter esses locks em I/O ou
drenagem. Escritas diretas privilegiadas fora do protocolo não são uma via suportada.

## 9. Classificação, histerese e freshness

| Resultado | Código/categoria | Elegibilidade |
| --- | --- | --- |
| Connect estabelecido | `connected` | Sucesso |
| Recusa | `refused` / ECONNREFUSED | Falha elegível do serviço TCP |
| Timeout | `timeout` / prazo local ou ETIMEDOUT | Falha elegível |
| Erro de rede classificado | `network_error`, código estático | Falha elegível vista pelo executor |
| Erro local de permissões/recursos/endereço local | `local_error`, código estático | Inelegível |
| Erro não classificado | `unclassified_error` | Inelegível |
| Cancelamento/capacidade/interrupção | Estado do run; sem medição TCP inventada | Não é sucesso/falha TCP |

Sem mensagens brutas de exceções, credenciais ou conteúdo de rede nos resultados.
Recusa/timeout/rede não provam equipamento desligado; o resultado é contextual ao
ponto de observação. Não emitir `degraded` para este check binário.

Estado confirmado inicial `unknown`; valores físicos/API `unknown/up/down`;
labels UI UNKNOWN/UP/DOWN. Três falhas elegíveis consecutivas confirmam DOWN;
dois sucessos consecutivos confirmam UP. Evidência oposta reinicia o contador
contrário. Inelegíveis e lacunas interrompem ambos os contadores, preservando
o estado confirmado. Limitar contadores a 3/2. Só mudança real cria transição.

Configuração nova cria estado UNKNOWN próprio e conserva o anterior como histórico.
Desabilitar preserva o último estado; habilitar de novo invalida direitos antigos
pela geração e reinicia contadores, sem apagar o estado conhecido da mesma revisão.
Monitoring nunca altera `Resource.row_version` por recolha/consolidação.

`valid_until = last_eligible_completed_at + 3 × interval_seconds`.
Se `now >= valid_until`, a condição efetiva é `stale`, preservando estado confirmado,
instante e resultado causal. Sem qualquer observação: UNKNOWN/`never_observed`.
Um erro local não renova freshness. STALE é calculado na leitura, não UPDATE nem
transição persistida. Incerteza temporal não fabrica amostras recentes.

## 10. Watermark e resultados fora de ordem

Sequência é monotónica por check e não reinicia com configuração/habilitação.
Cada estado tem `last_processed_sequence`, o watermark da revisão/geração aplicável.
Ao mudar geração/revisão,
fixar a fronteira das sequências já atribuídas; resultados anteriores não ganham
autoridade por chegarem depois. O reducer bloqueia a linha de estado.

| Entrada | Decisão determinística |
| --- | --- |
| UUID de run/resultado já reconhecido | Idempotência, sem nova aplicação/transição; payload contraditório é inconsistência |
| Revisão ou geração antiga | Preservar resultado técnico; não alterar estado, contadores, watermark ou freshness atuais |
| Sequência ≤ watermark | `late_sequence`; conservar evidência sem reaplicar |
| Sequência = watermark + 1 | Aplicar normalmente, se elegível |
| Sequência > watermark + 1 | Registar `sequence_gap`, reiniciar consecutividade, aplicar entrada atual e avançar watermark |

Skips/interrupções fecham a continuidade sem inventar medições e podem avançar
o watermark como eventos de execução. **Não esperar sequências ausentes**;
não recomputar o estado pela chegada tardia. Timestamps incoerentes com a ordem
causal produzem `clock_uncertain`, não renovam freshness e quebram a histerese.

Motivos delimitados: `applied`, `duplicate`, `superseded_configuration`,
`superseded_generation`, `late_sequence`, `sequence_gap`, `clock_uncertain`,
`identifier_closed`, `run_interrupted`. Uma execução terminal não reabre por
receber evidência tardia. T3 conserva essa evidência sem regredir o seu ciclo.

A espera por resultado ausente nunca bloqueia o reducer. Uma reserva física
incerta pode continuar a bloquear admissão por segurança: é um problema de prova
de encerramento, não uma fila de reordenação à espera de resultados.

## 11. Contrato das funções PostgreSQL

Nomes/interfaces abaixo são contratos a materializar na Etapa 2. Funções participam
na transação do chamador; não fazem COMMIT interno nem executam rede. O chamador
confirma o resultado em ligação independente nas fronteiras indicadas.

| Função proposta | Entradas/vínculos essenciais | Responsabilidade |
| --- | --- | --- |
| `monitoring.create_check` | ator, recurso, request UUID/hash, configuração | Check disabled, versão, estado UNKNOWN, recibo e audit atómicos |
| `monitoring.edit_check` | check, versão esperada, ator/request, configuração | Só disabled; nova revisão, recibo e audit; nunca habilita |
| `monitoring.set_enabled` | check, versão esperada, ator/request, bool | Comando operator; geração nova; programação/reset dos contadores; histórico preservado |
| `monitoring.claim_occurrence` | instância/epoch, check/ocorrência | T1 completo incluindo reserva comum, ou skip sem direito de rede |
| `network_control.reserve_operation` | domínio, causalidade, owner/epoch, endpoint, associação quando aplicável | Orçamento/endpoint atómicos; valida domínio, controller e barreira |
| `network_control.start_operation` | operation, owner/epoch, revisão/geração aplicáveis | CAS T2; nunca reautoriza operação já iniciada |
| `monitoring.complete_run` | run/operation, owner, resultado e prova local de fecho | T3; resultado/reducer/transição/conclusão atómicos |
| `network_control.close_operation` | operation/proprietário, prova `no_socket_created` ou `socket_closed` | Só encerra o direito antigo; não cria execução nem atualiza indevidamente estado |
| `network_control.mark_uncertain` | operação, proprietário/motivo | Mantém reserva e exclusividade; não liberta slot |
| `network_control.begin_identifier_close` | associação, ator, versão/intenção | C1 durável, sem declarar encerramento temporal |
| `network_control.finish_identifier_close` | associação/intenção, ator, versão atual | C2; associação, versão, barreira e auditoria final na mesma transação |
| `network_control.recover_abandoned` | plano/UUID estável, prova de proprietário/sessões e ator administrativo | Recuperação idempotente, sem rede e sem novos direitos |

Readiness/inspeção usam SELECT e não alteram estados para ultrapassar bloqueios.
Recuperação é administrativa explícita; role runtime não recebe EXECUTE irrestrito
de recuperação. Funções devolvem códigos fixos (`capacity_busy`, `endpoint_busy`,
`not_ready`, `stale_generation`, `operation_uncertain`, `identifier_closing`),
não texto SQL/driver. Limites de lock/statement explícitos e finitos.

Funções de escrita usam proprietário técnico NOLOGIN, sem superuser/DDL/poderes
globais, objetos qualificados e `search_path` fixo. Revogar EXECUTE de PUBLIC;
conceder só assinaturas necessárias. Validar `session_user`/domínio para impedir
worker Monitoring de atuar como Discovery. A autenticação/scopes humanos é da
aplicação confiada; não alegar que um ator passado como parâmetro autentica um
utilizador por si só. Sem DML direto runtime que contorne os protocolos.

## 12. RBAC, REST, idempotência e UI

### 12.1 Matriz sem herança

| Ação | Papel Monitoring necessário | Scope Inventory necessário |
| --- | --- | --- |
| Ler configuração/estado/histórico | `monitoring_reader` | `read_scope` |
| Criar/editar disabled | `monitoring_editor` | `update_scope` |
| Habilitar/desabilitar | `monitoring_operator` | `update_scope` |

Editor/operator não implicam reader, nem um ao outro. Uma atribuição Monitoring
não concede Inventory. A UI só apresenta dados com reader; comandos exigem a
atribuição adicional respetiva. Respostas de comandos sem permissão de leitura
contêm apenas confirmação/UUID/versões autorizadas, não um detalhe que contorne GET.
Scopes futuros continuam intersetados; esta etapa não implementa RBAC granular
global nem resolve o risco residual de existência transversal documentado INV-ID.

Criar/editar deixa o check disabled. Editar enabled dá `409 check_must_be_disabled`:
operator desabilita, editor edita, operator habilita explicitamente. Associação
encerrada bloqueia operacionalmente sem executar uma desabilitação em nome de
editor/worker. Não há reatribuição nem reabertura automática do alvo.

### 12.2 Recursos REST

Prefixo: `/api/v1/inventory/resources/{resource_id}/monitoring/checks`.

| Método/sufixo | Pedido e resposta |
| --- | --- |
| GET coleção | `page/per_page`; lista autorizada, total e paginação |
| GET `/{check_id}` | Configuração/revisão, row_version, enabled/geração, condição operacional e estado/freshness |
| POST coleção | `identifier_id`, namespace, porta; intervalo/timeout opcionais; cria disabled, 201/Location |
| PATCH `/{check_id}` | Campos de configuração explicitamente fornecidos, check disabled; 200 |
| POST `/{check_id}/enable` | Sem alvo substituto nem probe imediato; 200 |
| POST `/{check_id}/disable` | Impede novas admissões/inícios; conserva último estado; 200 |
| GET `/{check_id}/results` | `page/per_page`, filtros UTC opcionais `from/to`, intervalo `[from,to)` |
| GET `/{check_id}/transitions` | Mesmo contrato de paginação/tempo |

Defaults de paginação 20, máximo 100; ordem temporal descendente com UUID como
desempate; total/página sob snapshot READ ONLY. UTC com offset explícito. Payload
JSON estrito, sem campos desconhecidos/duplicados, máximo 16 KiB. UUIDs e tipos
numéricos estritos. Não aceitar endereço sobrescrito, resource_id fora do caminho,
origem/verificação, actor, quotas ou limiares de histerese do cliente.

Mutações exigem CSRF/origem e `Idempotency-Key` UUID; PATCH/enable/disable exigem
`If-Match` da row_version atual, com ETag forte
`"mon-check:{check_uuid}:{row_version}"`, também devolvido pelo detalhe.
A criação confirma scope Inventory atual na mesma
transação. Namespace do pedido tem de coincidir exatamente com o da associação;
IP/proveniência são obtidos pelo servidor. Recurso arquivado não admite configuração
ou habilitação. Recursos disabled/maintenance não iniciam novos probes; conservar
estado e suspender operacionalmente, exigindo sequência operator disable/enable
para rearmar após validação, sem habilitação implícita.

Recibo idempotente: autorizar scope antes da pesquisa; mesma chave/ator/conteúdo
reconhece resposta original sem repetir efeitos/auditoria, mesmo se a versão atual
já avançou. Chave com conteúdo diferente: 409. A UI consulta depois o estado atual;
não repete POST automaticamente após timeout/erro incerto.

O hash do pedido cobre método, recurso/caminho canónico, payload validado e versão
esperada; não inclui cookies, CSRF ou outros segredos transitórios. Pedidos noop
com estado/versão coerentes não acrescentam revisão ou auditoria de mutação.

Erros: 400 validação; 401/403 auth/RBAC; 404 indistinto inexistente/fora de scope;
409 versão, chave, alvo ou ciclo de vida; 413 tamanho; 415 media type; 503 contenção,
coordenação ou estado incerto. `operation_busy` preserva o contrato de erro do
encerramento INV-ID-01. Sem mensagens de exceções, SQL ou detalhes de outros scopes.

GETs só leem o domínio; autenticação normal mantém os efeitos existentes de
atividade de sessão. Sem DELETE, probe manual, dashboard global, alerta ou notificação.

### 12.3 Representação e interface

Detalhe inclui UUIDs contextualizados, endpoint/namespace, versão/geração,
`enabled`, condição operacional (`ready/disabled/blocked_target/blocked_resource/
blocked_controller`), estado confirmado, último resultado, contadores e freshness
derivada. READY do executor não prova alvo UP. Nunca confundir com estado
administrativo, identidade do equipamento ou uma observação Discovery histórica.

`ResourceAvailabilitySection` no detalhe Inventory reutiliza componentes existentes.
Mostra configuração, último estado/instante, causa técnica e históricos paginados;
preserva detalhe/formulário após erro, remonta ao mudar o UUID e não reutiliza
rascunho de outro recurso. Controlo de habilitação é separado do formulário.

## 13. Auditoria e privilégios técnicos

Eventos transacionais propostos:

| Evento | Transação |
| --- | --- |
| `monitoring.check.created` / `.configured` | Configuração + recibo + audit |
| `monitoring.check.enabled` / `.disabled` | Controlo/geração + recibo + audit |
| `monitoring.check.blocked` | Mudança real de condição operacional, sem repetir a cada poll |
| `monitoring.recovery.completed` | Plano idempotente de recuperação, sem rede |
| `network.operation.uncertain` / `network.recovery.completed` | Evidência de falha/recuperação, deduplicada |
| `inventory.identifier.close_pending` | C1; não afirma associação encerrada |
| `inventory.identifier.closed` | C2, preservando evento INV-ID-01 e sem duplicação em noop |

Contexto: ator/UUIDs, revisão/geração, causalidade e códigos estáticos, sem segredos.
Probes usam histórico técnico, não um evento audit por poll. Falha do audit nas
mutações atómicas reverte o efeito correspondente, sem inventar conclusão de C2.

| Principal | Privilégios máximos necessários |
| --- | --- |
| Runtime HTTPS/Discovery existente | SELECT delimitado Monitoring; EXECUTE de comandos API e operações do domínio Discovery; sem recuperação administrativa |
| Worker Monitoring dedicado | SELECT das colunas Inventory/config necessárias; EXECUTE de claim/start/complete/ack do seu domínio; sem passwords/sessões ou escrita Inventory |
| Proprietários técnicos NOLOGIN | DML por tabela/coluna estritamente necessário às funções; sem DDL, memberships privilegiadas ou GRANT OPTION |
| Migrator/admin | DDL/provisionamento e recuperação explicitamente autorizados |

Nome técnico proposto do worker: `livenet_monitoring_worker`; proprietários de
funções: `livenet_monitoring_functions` e `livenet_network_functions`, NOLOGIN.
Os nomes são detalhes de desenho, não roles já criados. Settings, ficheiros de
credenciais e entrypoints têm de distinguir esses principais sem reutilizar
password de administrador ou conceder acesso ao worker às tabelas security.

Sem DELETE/TRUNCATE dos runtimes, ownership, CREATE ou concessões globais. Preservar
grants INV-ID-01; o encerramento suportado passa por C1/C2 e proteção diferida de
integridade. Não usar um grant genérico para alterar incidentalmente Discovery.
As constraints security e o catálogo `ROLES` são ampliados; não atribuir papéis
Monitoring automaticamente ao operator existente nem conceder herança entre eles.

## 14. Integrações, migrations e incompatibilidades concretas

| Ponto existente | Alteração futura exigida |
| --- | --- |
| `backend/app/discovery/network.py` | Gate comum por porta; preservar `responded` para recusa em Discovery |
| `backend/app/discovery/worker.py` | Guard/cancelamento, espera bounded por capacidade e falha segura; manter C-E |
| `backend/app/discovery/coordinator.py` e journal | Não reconstruir grants; journal só arquiva após terminal confirmado, não por libertação de um slot |
| `backend/app/discovery/policy.py` | Namespace explícito de execução; ausência bloqueia rede, não inventa binding |
| `backend/app/discovery/service.py` | Preservar decisões/observações e filtro de identificadores manuais/encerrados |
| `backend/app/inventory/identifiers.py` | Integrar barreira/C1/C2 e nova ordem externa de locks, mantendo validação/versionamento/idempotência |
| `backend/app/security/models.py`, `service.py`, `access.py` | CHECK/catálogo RBAC e autorização Monitoring sem herança implícita |
| `backend/installation` | Novo CLI separado, catálogos/revisões, funções/grants mínimos e inspeção/recuperação |
| `frontend/src/pages/ResourceDetailPage.tsx` e tipos auth | Secção Availability e papéis novos; preservar componentes INV-ID-01/Discovery |

A baseline contém apenas papéis Inventory e alvos d002/b12b. Propostas de revisões
futuras, sujeitas a confirmar que continuam livres: application `d003a01a7230`
depois de d002; security `b12c01a7230` depois de b12b. Nesta etapa **nenhum ficheiro
de migration é criado**. Manter suporte de inspeção/backup às revisões anteriores
e classificação exata das tabelas por revisão; não reescrever ledgers.

A migration aplicacional cria objetos/constraints/funções ordenadamente, incluindo
FKs cíclicas diferidas e metadados de barreiras históricas. Controlador começa pausado;
não cria checks habilitados, permissões transitórias ou operações. A migration
security só amplia papéis válidos, sem atribuições automáticas. Provisionamento
do worker é explícito, fora do startup HTTPS.

A introdução de C1 tem efeito observável aprovado: `503 operation_busy` pode deixar
intenção durável/associação temporalmente aberta e rede bloqueada. Não ocultar isso
como rollback completo. Expor a condição aditiva sem mudar o enum temporal existente.

A autorização atual resolve, para este incremento, a previsão Celery/Redis e os
valores de histerese/freshness antes por reconfirmar. Não reabre os originais F0
nem encerra F1. O namespace Discovery para coordenação não resolve a ausência de
namespace probatório nas observações. A adenda de 30 dias prevalece sobre os 90
dias históricos das verificações, sem autorizar limpeza.

## 15. Matriz de testes e aceitação por etapa

Só a validação documental é executada na Etapa 1. A matriz é trabalho futuro,
com relógios/probes simulados, guarda que proíbe sockets de deteção e PostgreSQL
descartável via Unix socket/listen_addresses vazio. Nunca usar DEV para fixtures.

| Etapa / testes | Casos obrigatórios | Critério de saída |
| --- | --- | --- |
| 1 / DOC-01..05 | D-01..07/RBAC presentes; fronteiras T/C; entidades/funções/API; referências; distinção aprovado/proposto/implementado | Documento coerente; sem mudança operacional, migration ou código funcional |
| 2 / PG-01..06 | Tipos/CHECK/FK; configs imutáveis; índices parciais 10/1; trigger C2; segurança das funções; roles/grants e duas cadeias | Migration só no cluster isolado; constraints/ACL reais demonstradas; histórico/ledgers anteriores preservados |
| 3 / NC-01..06 | Corrida Discovery×Monitoring para 11.º slot; endpoint repetido; incerto conta; ack/fecho; owner desconhecido; controller pausado | Nunca ultrapassa 10/1, não liberta por TTL e não gera rede na instalação |
| 3 / TX-01..08 | T1/T2 antes/depois COMMIT; perda de resposta; confirmação independente; publicação/consumo único; T3 perdido/duplicado | T1/T2 incertos não fazem connect; T3 incerto nunca repete probe; estados duráveis coerentes |
| 3 / IP-01..08 | C1 antes de T1/T2; C1 na janela T2/connect; socket ativo; sessão PG perdida; owner desconhecido; C2; timeout; retry/version conflict | C2 só confirma depois de ausência demonstrada de capacidade física; erro não afirma encerramento |
| 4 / DISC-01..05 | C-E completo, 1 permit/porta, recusa continua resposta Discovery, capacidade não cria observação falsa, filtro INV-ID e namespace desconhecido | Nenhuma autorização reconstruída, scan automático ou regressão de histórico/identidade |
| 5 / SCH-01..06 | Defaults/limites, primeiro intervalo, atrasos, skips/overlap, reinício, clock/leadership | Sem backlog, replay, dupla execução ou I/O no HTTPS |
| 5 / TCP-01..05 | Connected/refused/timeout/network/local/unclassified; fecho em todos os caminhos; deadline absoluto | Sem recusa UP; sem erro local DOWN; socket fechado antes de ack |
| 5 / RED-01..08 | 3/2 e reset; fronteira freshness; `N+1,N`; duplicado contraditório; revisão/geração antiga; lacuna; timestamps incoerentes; watermark | Sem regressão, replay ou espera indefinida por amostra ausente; aplicação/transição atómicas |
| 6 / API-01..06 | Combinações RBAC sem herança; scopes; CSRF/origem; CAS/idempotência; payload/paginação; erros sanitizados | Editor não habilita/desabilita; fora de scope indistinto; sem endpoint manual |
| 6 / UI-01..05 | Secção/leitura; papéis cumulativos; formulário após erro; mudança de recurso; resultado incerto sem POST automático | UX não concede poderes nem executa probes ao abrir detalhe |
| 7 / OPS-01..05 | Preflight/backup; cutover comum; falha/recuperação; rollback compatível; ausência de ativação automática | Runbook e artefactos aprováveis; operação apenas sob autorização separada |

Falhas injetadas em COMMIT/fsync/journal C-E, perda de liderança e processos
temporários são ensaios controlados. Mocks não substituem prova PostgreSQL de
locks, índices, constraints, privilégios e visibilidade de COMMITs.

## 16. Sequência de implementação e operação futura

1. **Etapa 1 atual:** consolidar este documento, conferir referências e contratos.
2. **Etapa 2 proposta:** modelos SQLAlchemy e migrations isoladas, constraints,
   funções transacionais, security/ACL e fixtures PG-01..06. Não criar scheduler,
   API, serviço ou probes; não aplicar nada no DEV.
3. Controlador comum e protocolos T/C; provas NC/TX/IP com executores simulados.
4. Adaptação Discovery, preservando C-E e INV-ID-01; regressões específicas.
5. Scheduler/worker TCP/reducer isolados, provas SCH/TCP/RED.
6. API/RBAC/frontend e testes específicos, sem probes reais.
7. Preparação operacional separada: bindings, credenciais, supervisão, backup,
   artefactos, ativação e rollback; executar somente após nova autorização.

Ficheiros futuros previstos: `backend/app/monitoring/{models,schemas,service,
scheduler,worker,probe,reducer,routes,access}.py`, `backend/app/network_control/`
para contratos/controlador/recuperação, alterações localizadas de integração acima,
testes dedicados, `frontend/src/api/monitoring.ts`,
`frontend/src/components/ResourceAvailabilitySection.tsx` e
`docs/operations/mon-disp-01.md`. Estes caminhos são propostas, não ficheiros já
implementados por este documento.

Ativação exige janela com admissões bloqueadas, fila/journal limpos, backup
atualizado e todos os executores antigos encerrados antes de permitir rede comum.
Não ativar Monitoring enquanto Discovery não participar no controlador. Arranque
com configuração antiga sem namespace não usa fallback de rede; mantém execução
bloqueada e histórico legível. Habilitação de cada check continua explícita.

Rollback precisa de filtro INV-ID-01, C-E **e** controlador comum. O artefacto C-E
do INV-ID-01 não satisfaz D-04 sozinho. Sem artefacto compatível, parar os executores
de rede e preservar aplicação/dados; sem downgrade, restore automático, reabertura
de permissões ou remoção de evidências. Conservar ferramentas administrativas que
reconhecem as revisões novas, separadas de qualquer servidor de rollback.

## 17. Limites e prontidão

Não há atomicidade entre COMMIT e chamada OS. A barreira C1/C2 resolve o requisito
de encerramento impedindo confirmação enquanto uma tentativa anterior conservar
capacidade física; heartbeat/fencing sozinhos não o resolvem. Operações já iniciadas
terminam cooperativamente dentro do timeout. Incerteza pode reduzir/bloquear
capacidade até prova administrativa; não confundir isso com espera do reducer.

Binding incorreto de namespaces pode separar artificialmente endpoints físicos.
TCP não prova identidade. Dados crescem sem limpeza autorizada. Permissões SQL
privilegiadas e processo confiado comprometido estão fora da garantia. Os papéis
globais atuais não constituem implementação nova de scopes granulares.

Não restam decisões funcionais adicionais bloqueantes: D-01–D-07, RBAC e
clarificações estão aprovadas. Bindings de rede/namespace, credenciais, atribuições
de papéis, supervisão e janela são parâmetros/autorizações operacionais posteriores.
Esta consolidação permite propor a Etapa 2 isolada; não a executa por extensão,
não ativa Monitoring nem altera o DEV.
