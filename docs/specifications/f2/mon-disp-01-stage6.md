# MON-DISP-01 — Etapa 6: API, RBAC e Disponibilidade isolados

Data: 2026-11-19 UTC. F2, sem declarar F1 concluída.
Referência: [contrato](mon-disp-01.md), [Etapa 4](mon-disp-01-stage4.md) e
[Etapa 5](mon-disp-01-stage5.md). HEAD preservado d399a90; origin/main a933648.
Implementação isolada, sem migrations/grants/configuração/serviços DEV alterados.

## REST implementado

Prefixo `/api/v1/inventory/resources/{resource_id}/monitoring/checks`:

| Método e sufixo | Contrato |
| --- | --- |
| GET coleção | items/total/page/per_page, default 20, máximo 100 |
| GET /{check_id} | configuração atual, versão, condição operacional, estado/freshness, último resultado; ETag forte |
| GET /{check_id}/state | mesma representação consolidada autorizada, sem escrever o domínio |
| POST coleção | identifier_id/namespace/port, interval_seconds/timeout_ms opcionais; cria desabilitado, 201/Location |
| PATCH /{check_id} | campos explicitamente fornecidos; somente desabilitado, 200 |
| POST /{check_id}/enable ou /disable | corpo JSON vazio, 200; enable não reclama ocorrência nem cria probe |
| GET /{check_id}/results ou /transitions | paginação e filtros from/to UTC com Z ou +00:00; intervalo [from,to) |

Coleção ordena created_at/UUID descendentes; históricos ordenam timestamp/UUID
descendentes. Total e página sob REPEATABLE READ, READ ONLY. Históricos incluem
revisão e namespace/IPv4/porta dessa versão imutável, não da configuração atual.
Não existem DELETE, probe manual, dashboard global, alertas ou notificações.

JSON máximo 16 KiB, application/json, sem chaves desconhecidas/duplicadas,
NaN/Infinity, bool como número, UUID não canónico, porta/intervalo/timeout fora dos
limites. Query desconhecida/duplicada ou data sem offset UTC é recusada. Nenhum
alvo, origem, ator ou estado de histerese arbitrário é aceite do cliente.

Mutações exigem Idempotency-Key UUID. PATCH/enable/disable exigem If-Match forte
`"mon-check:{check_uuid}:{row_version}"`; criação rejeita If-Match. Todos os
comandos devolvem apenas id/row_version/revision/enabled e ETag/Location. Operador
ou editor sem reader não recebe configuração/histórico através da resposta.

Erros: 400 validação/versão inválida, 401 sessão ausente, 403 RBAC/CSRF/origem,
404 igual para inexistência/fora de scope, 409 versões/chaves/alvos/ciclo de vida,
413 tamanho, 415 media type e 503 indisponibilidade/contenção/COMMIT incerto.
SQL/exceções/credenciais não são apresentados. Enable com controlador pausado
retorna 503; criação/edição desabilitada continuam possíveis.

## RBAC efetivo

| Operação | Papel Monitoring | Inventory |
| --- | --- | --- |
| GET configuração/estado/históricos | monitoring_reader | read_scope |
| Criar/editar desabilitado | monitoring_editor | update_scope |
| Habilitar/desabilitar | monitoring_operator | update_scope |

Não há herança entre os três papéis Monitoring. A atribuição não concede Inventory.
A autenticação existente passa a reconhecer explicitamente os três papéis físicos
permitidos por b12c; não os atribui nem muda login/sessões/cookies. O modelo
Security retém a metadata histórica b12b para a instalação padrão; a extensão
física é a migration b12c opt-in já preparada. Não usar create_all como instalação
Monitoring. As migrations históricas não foram reescritas.

Scopes vêm exclusivamente de InventoryAccess no servidor. O pai é validado antes
do recibo e o predicado é repetido dentro da mesma transação após as funções
obterem locks na ordem canónica. Perda de scope reverte configuração/recibos/audit.
Check UUID tem de pertencer ao recurso do caminho; não há pesquisa transversal.
O modelo real atual mantém grants globais: isto não introduz scopes granulares
nem decide a futura divulgação de existência transversal referida em INV-ID-01.

CSRF e origem usam o hook de segurança existente para todos os caminhos Inventory.
GETs não alteram o domínio, mas conservam a atividade normal de sessão.

## Persistência HTTP e auditoria

Nova função monitoring.http_command, apenas runtime HTTPS, com owner NOLOGIN,
search_path fixo e sem EXECUTE PUBLIC. O envelope vincula ação/método, recurso,
check, payload parcial original e versão esperada. JSONB canónico torna a ordem
das chaves irrelevante; cookies/CSRF não entram no hash.

O recibo externo é procurado antes de fundir um PATCH com a configuração atual.
Repetição do mesmo pedido reconhece a resposta original mesmo após avanço de
versão ou arquivo do recurso, sem nova configuração ou evento. Chave/conteúdo
diferente dá 409. Pedido novo a recurso arquivado é recusado.

O envelope delega os serviços SQL existentes com uma chave interna nova e conserva
um segundo recibo HTTP, partilhando o evento causal. Ambos, versão, configuração
e auditoria ficam no mesmo COMMIT. Não duplica audit; noop conserva o evento causal
anterior. Locks mantêm a ordem comando → barreira/endereço → recurso → check.
Não é adquirido antecipadamente um lock de recurso que inverta C1/C2.

monitoring.check_view é leitura delimitada e permitida ao runtime, depois da
verificação HTTP de scope. Não concede escrita, autorização de probe ou qualquer
poder ao worker para comandos HTTP. Runtime continua sem claim_occurrence;
worker continua sem http_command. Os grants mínimos são apenas preparados no
instalador opt-in; não é executado grant-runtime ou GRANT no DEV.

COMMIT HTTP incerto dá 503 sem repetição de escrita pelo cliente. A chave original
pode reconhecer o efeito confirmado, sem novo evento/probe. O teste injeta erro
após COMMIT real, verificando precisamente esta recuperação idempotente.

## Rearme e condição operacional

Foi corrigida uma lacuna de persistência relativamente ao contrato já aprovado:
Resource a regressar de maintenance/disabled podia voltar a executar sem rearme.
Trigger preparado em d003 grava resource_rearm_required nos checks habilitados,
incrementa a sua row_version/geração, quebra contadores e audita a transição na
mesma transação da mudança administrativa. Não altera Resource.row_version por
polls ou resultados. Atualizações repetidas não repetem o evento bloqueado.

Regresso a active não limpa o bloqueio. Enable noop também não o limpa: operator
tem de desabilitar e habilitar explicitamente, com versões atuais e recurso/alvo
válidos. Scheduler/T1/T2 já respeitam blocked_reason/geração; não há rearmamento
automático nem nova autorização do editor.

Detalhe apresenta operational_condition ready/disabled/blocked_target/
blocked_resource/blocked_controller. READY não comprova UP. Estado confirmado é
preservado; effective_state distingue disabled, blocked, stale, unknown, up e down.
Relógio incerto não é apresentado como disponibilidade confirmada recente.

## Interface

ResourceAvailabilitySection no detalhe Inventory, sem mudar o layout existente:

- Só reader com leitura Inventory vê dados; comandos exigem o papel adicional e
  inventory_editor. Editor não habilita; operator não recebe formulário de edição.
- Seleção explícita da associação IPv4 contextualizada, namespace mostrado,
  intervalo/timeout e comandos separados de configuração/habilitação.
- Confirmado/efetivo, freshness, última observação e causa técnica delimitada.
- Resultados e transições paginados, incluindo contexto/revisão histórica.
- Formulário conserva o rascunho em erro, consulta posterior e refresh. Mudança
  real de UUID remonta a secção e elimina o rascunho do recurso anterior.
- Erro 409/timeout/503 bloqueia novas ações até consulta explícita. Não repete
  POST/PATCH automaticamente; GET de reconciliação não produz um novo comando.
- Request client só acrescenta Idempotency-Key/If-Match quando explicitamente
  fornecidos; mantém HTTPS, mesma origem, CSRF, cookies e cache no-store existentes.

## Ficheiros desta etapa

Criados:

- backend/app/monitoring/api.py
- backend/tests/test_monitoring_api.py
- frontend/src/api/monitoring.ts
- frontend/src/components/ResourceAvailabilitySection.tsx
- frontend/src/pages/resource-availability.test.tsx
- docs/specifications/f2/mon-disp-01-stage6.md

Complementados:

- backend/app/__init__.py — registo de blueprint, sem worker/scheduler.
- backend/app/security/service.py — decoder dos três papéis.
- backend/app/security/models.py — comentário sobre metadata histórica.
- backend/installation/monitoring_storage.py — EXECUTE preparado e delimitado.
- backend/installation/sql/mon_disp_01_v1_functions.sql — envelope, leitura e rearme.
- frontend/src/api/client.ts — headers específicos.
- frontend/src/pages/ResourceDetailPage.tsx — secção Disponibilidade.

SQL de d003/b12c continua preparado, não aplicado no DEV; não se criam revisões
Alembic adicionais. Todos os ficheiros legítimos das Etapas 4–5 são preservados.

## Validação e riscos

Fixtures PostgreSQL 16 descartáveis, Unix socket privado, listen_addresses vazio,
SID/data_directory verificados e confirmação de identidade antes da paragem.
Autenticação real, CSRF/cookies e runtime com ACL restrita nos testes HTTP; mocks
para browser e fault injection. Nenhum probe ou job operacional, TCP real ou
configuração privada DEV usado. O reset do rate limiter só existe no fixture da
base descartável; não foi alterado o controlo de tentativas da aplicação.

Resultados finais:

- Ronda backend dirigida: **277 passed**, em 160,52 s, nos módulos monitoring_api,
  monitoring_storage, monitoring_worker, monitoring_command, network_controller,
  discovery_controlled, discovery_postgres_lifecycle, inventory_identifiers e
  security_api. Sem warnings não tratados.
- Após contextualizar o histórico por revisão/endpoint: **3 passed, 30 deselected**
  no módulo API, incluindo um caso novo. Total **278 casos backend distintos**
  aprovados em execuções dirigidas, não uma execução única da suite completa.
- Frontend: **66 passed** em resource-availability, resource-identifiers,
  resource-discovery, inventory e session. Repetição final afetada: **17 passed**
  em resource-availability. Não somar a repetição como novos casos.
- npm run typecheck aprovado. Sintaxe Python, whitespace e referências verificados.
- Injeção pós-COMMIT real valida e captura explicitamente o aviso SQLAlchemy
  esperado pela transação artificialmente desassociada; não se suprimem warnings
  globais. Fixtures têm chave CSRF sintética válida e reset isolado de throttles.

Riscos/limites: não há prova operacional ou TLS/browser Windows nesta etapa;
scopes granulares globais continuam fora de âmbito. A ativação depende de
migrations/grants/bindings/credenciais próprios e do cutover Discovery para o mesmo
controlador. O endpoint legado de encerramento INV-ID-01 ainda precisa do adaptador
C1/C2 antes de ativar d003 no serviço completo; a proteção diferida bloqueia o
encerramento legado, não autoriza contorná-la. Nenhuma destas operações é realizada.

## Proposta Etapa 7 — não iniciada

Preparar preflight, backup verificado, artefactos e hashes, dependências INV-ID
C1/C2, cutover comum Discovery, configuração/credenciais do worker, grants mínimos,
revisão de supervisão, validação sem scans e rollback compatível com histórico,
auditoria/journal e reservas incertas. Drenagem e admissões bloqueadas antes de
intervenção; nenhuma libertação por TTL ou retorno a workers legados com filas ou
reservas por resolver. A execução operacional e qualquer commit/push exigem
autorização separada.
