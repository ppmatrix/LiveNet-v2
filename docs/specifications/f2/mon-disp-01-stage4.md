# MON-DISP-01 — Etapa 4: integração Discovery isolada

Data: 2026-11-19 UTC. Contratos preservados:
[MON-DISP-01](mon-disp-01.md), [persistência](mon-disp-01-stage2.md),
[controlador](mon-disp-01-stage3.md),
[Discovery C-E](../../operations/dev-stability-01-discovery.md) e
[INV-ID-01](../../operations/inv-id-01.md).

## Consolidação local das Etapas 1–3

Commit `d399a90f8ba9e0bea740f6a3c59c36e3980223bb`:
`feat(monitoring): add isolated persistence and network controller`.
Progenitor direto `a933648efc546259a5ae276b9e43c9da156d9d62`.
18 ficheiros, exclusivamente Python/SQL/documentação de implementação e testes;
index comparado ao worktree e verificados sintaxe/whitespace/âmbito. Não inclui
configuração privada, chaves, certificados, journals, logs, backups ou builds.
Nenhum push. A Etapa 4 não faz parte deste commit.

## Fronteira de ativação

`app.discovery.controlled.ControlledWorker` é uma classe opt-in separada. Reutiliza
Worker.run_one e Coordinator sem reimplementar claim, permissões, journal,
confirmação, observações ou transições. Routes/instalador continuam a construir
o Worker original, com a configuração operacional anterior intacta. Nenhuma
factory importa/instancia o novo worker automaticamente.

Discovery Policy aceita opcionalmente `network_namespace`, string explícita com
regex `[a-z0-9][a-z0-9._:-]{0,254}`. Campo ausente conserva exatamente o snapshot
anterior; não se infere por CIDR. Campo fornecido inválido é recusado, incluindo
null. O worker controlado exige namespace e factory de controlador. O Worker
legado recusa executar jobs quando a política já contém namespace: não há fallback
silencioso para probes sem orçamento comum. Políticas legadas sem esse campo
mantêm o percurso operacional anterior, que esta etapa não ativa nem substitui.

A configuração e a allowlist comum precisam do mesmo binding administrativo.
A presença de namespace num job novo não altera a identidade das observações
nem torna contextualizados os IPv4 históricos. Repository._matches e a lógica
de filtros INV-ID-01 permanecem inalterados.

## Fluxo por operação

1. C-E autentica/autoriza submissão pela API existente; confirma o job antes da
   publicação do grant transitório. O worker consome-o antes do claim.
2. O journal C-E é fsync anterior ao efeito; claim running e auditoria são
   confirmados por leitura independente, sem modificação deste protocolo.
3. ControlledProbe liga-se ao objeto active_attempt original e revalida o job,
   snapshot e pertença do IPv4 ao alvo autorizado. Só então percorre portas.
4. Cada porta recebe Endpoint explícito e uma autoridade C-E local de uso único,
   além da reserva PostgreSQL comum. O controlador confirma COMMIT e bindings;
   nenhuma consulta de job running cria autorização de rede.
5. Antes do socket, a autoridade consome o direito por operação e revalida guard,
   journal/owner, active_attempt e cancelamento. Só depois o wrapper pode conectar.
6. DiscoverySocket faz um único connect_ex não bloqueante. Polls de no máximo
   50 ms usam o menor deadline absoluto entre operação e job. Não reinicia prazo,
   não repete connect e trata writable posterior ao deadline como timeout.
7. O wrapper possui um único handle, sem callbacks destacados. close físico
   antecede o ack SQL e a libertação. Falha de fecho mantém reserva/evidência.
8. Só após confirmação independente do fecho a evidência regressa ao pipeline
   original de observações. Refused continua responded em Discovery; não é
   convertido em sucesso Monitoring nem prova de identidade.
9. O journal só é arquivado pelo C-E original depois de confirmar o terminal.
   Qualquer incerteza comum bloqueia C-E antes de inventar observação negativa.

Timeout, cancelamento e ausência de capacidade não autorizam nova tentativa da
mesma operação. COMMIT incerto de reserva/T2/fecho não provoca retry do socket;
o journal permanece evidência e a recuperação é explícita. Saturação bloqueia
conservadoramente a tentativa, sem fila alternativa nem observação falsa.

## Liderança, confirmação e concorrência

register_discovery_controller é um helper explícito: usa a sessão já eleita C-E,
identidade de processo do journal e host_id previamente fixado; regista uma
instância nova e confirma independentemente identidade, epoch e liderança.
Não adquire liderança nem lê configurações operacionais por iniciativa própria.
A inicialização composta conserva o lock do Coordinator: READY não é publicado
pela API enquanto se prepara a dependência comum.

Foi acrescentada inspect_instance, função de leitura delimitada ao domínio do
caller e lease vivo, com EXECUTE apenas runtime/worker. O SQL/grants preparados
de d003 são complementados; nenhuma migration ou grant é aplicado no DEV.

O acesso à sessão de liderança C-E é serializado por RLock, porque o mesmo guard
pode ser chamado pelo loop e pelos probes. O guard comum ignora entradas locais
T1 ainda não publicadas; essas são confirmadas pelo próprio T1 antes de receber
permissão. Falhas de liderança continuam a cancelar e bloquear. Entradas já
resolvidas não causam fencing por snapshots obsoletos de uma enumeração local.

## Ficheiros da Etapa 4

- `backend/app/discovery/controlled.py`: worker, probe, socket e autoridade opt-in.
- `backend/app/discovery/policy.py`: namespace explícito opcional compatível.
- `backend/app/discovery/worker.py`: impedir fallback quando namespace está configurado.
- `backend/app/network_control/controller.py`: guard concorrente com T1/resolução.
- `backend/app/network_control/store.py`: confirmação independente de instância.
- `backend/installation/monitoring_storage.py`: grant mínimo inspect_instance.
- `backend/installation/sql/mon_disp_01_v1_functions.sql`: inspect_instance.
- `backend/tests/test_discovery_controlled.py`: integração PG/journal real e sockets simulados.
- Este documento. Não são alterados endpoints, filtros de identidade ou dados.

## Validação isolada

Fixtures reaproveitadas da Etapa 2: PG16 inicializado de raiz, fsync ligado, Unix
socket privado e listen_addresses vazio; SID/data_directory verificados, incluindo
identidade antes da paragem do recurso descartável. Nenhuma configuração ou base
DEV é lida. Uma guarda proíbe sockets de deteção reais.

Os testes executam o pipeline C-E com journal privado real e sessões PostgreSQL
runtime restritas; sockets são doubles sem rede. Incluem admissão concorrente,
10/1 combinado, uma reserva por porta, falhas COMMIT antes/depois do efeito SQL,
confirmação perdida, journal indisponível/corrompido, perda de liderança, fecho
falhado, deadline absoluto, cancelamento cooperativo, jobs antigos sem grants,
reinício sem replay, sem namespace/controlador e sem fallback legado.

Resultados:

- Módulo novo: **36 passed**, em 23,29 s, após todas as correções.
- Ronda alargada: **183 regressões aprovadas** nos módulos network_controller,
  monitoring_storage, discovery, discovery_postgres_lifecycle e inventory_identifiers.
- **219 casos distintos aprovados**, em execuções dirigidas; não foi executada a
  suite completa do produto. A ronda alargada também encontrou uma expectativa
  temporal inadequada no teste novo de saturação: foi substituído o connect
  artificialmente bloqueante por polling controlado, com timeout TCP 5 s e job
  30 s. O teste corrigido passou na ronda final, mantendo os limites 10/1.
- A injeção de resposta COMMIT perdida foi limitada à thread da transação-alvo,
  para não interferir nos COMMITs de leitura concorrentes do guard.
- O teste de writable tardio confirma timeout, nunca evidência positiva.

## Limites e operação futura

- Esta integração **não está ativada**. A aplicação operacional usa o código já
  carregado e nenhum processo/serviço/configuração foi substituído.
- Não há prova de TCP real ou comportamento de equipamentos nesta etapa; só
  sockets simulados. Não são criados scheduler ou executor Monitoring.
- Falha, saturação ou corrida de cancelamento que impeça T2 pode exigir revisão
  administrativa. É bloqueio conservador; não há auto-retry nem descongelamento.
- Recuperação C-E de jobs não dispensa resolver separadamente reservas comuns e
  identidades físicas. C-E READY isolado não autoriza contornar esse bloqueio.
- O cutover futuro exige migrations/grants, bindings/host_id, credenciais, backup,
  drenagem, supervisão e rollback compatível. Não regressar ao transporte legado
  com operações comuns por resolver. Não há autorização operacional implícita.

## Proposta Etapa 5 — não iniciada

Implementar scheduler e executor Monitoring em processo independente do HTTPS,
utilizando este controlador, autorizações persistentes próprias e direitos
transitórios T1/T2. Testar relógio/agendamento sem backlog, classificação TCP,
histerese 3/2, watermark/lacunas/resultados tardios, cancelamento e recuperação,
com PostgreSQL descartável e sockets simulados. Preservar a separação RBAC e
checks desabilitados por defeito. Nenhuma ativação ou novo serviço sem autorização.
