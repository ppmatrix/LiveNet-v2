# SEC-RBAC-01 — administração de papéis de utilizadores existentes

A API SEC-RBAC-01 foi publicada em DEV com Security b12d. Desde 2 de dezembro
de 2026, DEV usa Security `b12e01a7230` e a conta `security-admin` possui os
cinco papéis operacionais atribuídos pela API, além de `security_admin`.

## Interface e autorização

A API existente de autenticação local, sessões, cookies, origem HTTPS e CSRF é
reutilizada. Papel global explícito `security_admin` na mesma tabela
`security.global_role_grants`. Sem herança: este papel não concede leitura/escrita
Inventory nem poderes Monitoring. inventory_editor ou monitoring_operator não
conferem administração de utilizadores. Não são aceites identidades/papéis por
headers, campos do payload ou flags de configuração.

| Método | Caminho | Contrato |
| --- | --- | --- |
| GET | `/api/v1/admin/users/{user_id}/roles` | Conta existente, papéis globais, revisão e ETag; somente security_admin ativo |
| PUT | `/api/v1/admin/users/{user_id}/roles/{role}` | Acrescenta um papel existente, preservando todos os outros |
| DELETE | `/api/v1/admin/users/{user_id}/roles/{role}` | Remove apenas esse papel |

PUT/DELETE exigem CSRF/origem e `If-Match` devolvido pelo GET. Corpo ausente ou
objeto JSON vazio. UUID canónico, papel conhecido, sem query parameters ou payload
para alterar ator/scope/versão. Limite 1 KiB. Não cria utilizadores/papéis, não
altera passwords/status e não fornece permissões PostgreSQL.

Papéis disponíveis: inventory_reader, inventory_editor, monitoring_reader,
monitoring_editor, monitoring_operator e security_admin. O âmbito continua global,
conforme o modelo atual; não se cria uma hierarquia ou modelo paralelo de scopes.

Respostas GET/mutação contêm user_id/login/status/roles/revision e ETag
`"rbac:{UUID}:{SHA256}"`. Mutações acrescentam changed e audit_event_id. Não devolvem
hashes de passwords, sessões, tokens ou credenciais. Cache-Control: no-store.

Erros sanitizados: 401 não autenticado; 403 sem administração ou autoatribuição vedada;
404 alvo inexistente (só depois de autorização); 400 papel/payload/UUID inválido;
428 versão ausente/inválida; 409 version_conflict ou last_administrator; 413 corpo
excessivo; 503 falha de persistência/preparação/timeout. Nenhum retry automático.

## Concorrência e auditoria

Reutiliza-se o padrão Inventory de revisão derivada/advisory locks, sem coluna ou
tabela nova. SHA-256 da lista ordenada de pares UUID-da-atribuição/papel: remover e
repor o mesmo papel produz outra revisão, detetando ABA. If-Match é comparado
antes de qualquer efeito. PUT de papel já existente ou DELETE de ausente, com
revisão corrente, são no-op: preservam revisão e não duplicam auditoria.

A função transacional toma um advisory lock comum SEC-RBAC-01 e bloqueia as contas
ator/alvo por UUID crescente. Revalida ator ativo e security_admin depois dos
locks; uma revogação entre autenticação HTTP e mutação impede a operação. O lock
comum serializa alterações de autoridade e a contagem de administradores ativos.
Não mantém locks de sessões durante a transação RBAC.

Desde Security `b12e01a7230`, um administrador ativo pode atribuir a si próprio
`inventory_reader`, `inventory_editor`, `monitoring_reader`, `monitoring_editor`
e `monitoring_operator`. Cada atribuição passa pela mesma autorização, revisão e
auditoria que uma atribuição a outra conta. Uma conta sem `security_admin` não
pode atribuir papéis, incluindo `security_admin`, a si própria ou a terceiros.
O último `security_admin` **ativo** continua protegido contra remoção.
Contas disabled não satisfazem essa salvaguarda. Duas renúncias simultâneas deixam
pelo menos um administrador ativo. A administração de status de utilizadores não
é implementada aqui; um mecanismo futuro de desativação tem de usar a mesma
salvaguarda/ordem de locks. Escritas privilegiadas fora do protocolo não estão
abrangidas pela garantia.

Alteração e evento audit.events são uma única transação. Eventos:
`security.role.granted` / `security.role.revoked`, ator autenticado, UUID da
atribuição, user_id/papel/scope, papéis e revisões anteriores/posteriores, instante
UTC do PostgreSQL e contexto SEC-RBAC-01. Falha na auditoria reverte a atribuição.
Recusas não produzem eventos de atribuição; os efeitos normais da autenticação
mantêm-se. Em COMMIT/resposta incertos, consultar GET/ETag e auditoria antes de
qualquer decisão; não repetir automaticamente a escrita com versão antiga.

## Persistência, migration e privilégios

Migration opt-in Security **b12d01a7230**, filha de b12c01a7230, sem nova migration
Application. Amplia somente o CHECK dos nomes de papéis e acrescenta três funções:

- `security._rbac_view(uuid)`: helper privado, sem EXECUTE ao runtime;
- `security.read_user_roles(uuid,uuid)`: consulta com autorização administrativa;
- `security.change_user_role(uuid,uuid,text,text,text)`: mutação delimitada.

SECURITY DEFINER com search_path fixo pg_catalog, objetos explicitamente
qualificados, sem SQL dinâmico a partir de pedidos; EXECUTE removido de PUBLIC.
Só as duas funções públicas recebem EXECUTE para o runtime configurado. Não se
concede INSERT/UPDATE/DELETE em global_role_grants ao runtime, nem novos privilégios
ao worker Monitoring. O proprietário é o migrator existente, que já possui as
tabelas security/audit; o papel e as suas credenciais continuam uma fronteira
administrativa confiada, não credenciais entregues ao processo HTTPS. Como nos
contratos de funções Monitoring, o runtime autenticado é confiado para vincular
p_actor à identidade validada; comprometimento das credenciais runtime não é
resolvido por esta API.

A migration não cria administradores nem atribui papéis. Recusa downgrade
automático, preservando autoridade/auditoria. Metadata histórica b12b do instalador
standard e alvos de instalação anteriores são preservados; não usar create_all
ou initial-user para preparar este incremento.

Os loaders Discovery/Monitoring aceitam explicitamente Security b12c, b12d e
b12e com Application d003. Revisões desconhecidas continuam a bloquear o arranque.
As revisões históricas e os alvos do instalador standard são preservados.

### Publicação da autoatribuição em DEV

A revisão opt-in `b12e01a7230` substitui apenas o corpo de
`security.change_user_role`. Preserva o proprietário, os privilégios, as
atribuições existentes e a auditoria.

Antes da janela, empacotar a partir da raiz do repositório, selecionando apenas
os caminhos do manifesto abaixo. O pacote é incremental e pressupõe o runtime
DEV existente, incluindo as dependências Python. A cadeia histórica inclui a
revisão b12b e o módulo de pré-requisitos que essa revisão importa.

```bash
tar -czf /tmp/livenet-rbac-b12e.tar.gz \
  -T infra/dedicated/monitoring-dev/rbac-release-files.txt
```

Sobrepor o pacote a uma cópia da instalação para a validação prévia. Executar
`--check-package` com o Python da instalação e `PYTHONPATH` apontado para o
`backend` dessa cópia. O resultado esperado é `PACKAGE_OK`, obtido sem ligação
ao PostgreSQL. Só iniciar a janela depois dessa confirmação.

1. Confirmar Application `d003a01a7230` e Security `b12d01a7230`. Drenar o
   Monitoring e confirmar que Discovery não tem trabalhos ativos antes de parar
   o portal. Publicar o pacote validado sob custódia root.
2. Como identidade administrativa da instalação, com `config` definido para a
   configuração privada DEV, aplicar a revisão opt-in:

   ```bash
   base=/opt/livenet/monitoring-pilot
   PYTHONPATH="$base/backend" "$base/.venv/bin/python" -B \
     -m installation.rbac_upgrade --config "$config"
   ```

   Aguardar `CONFIRMED`. Se o resultado for incerto, consultar a revisão e a
   função instalada antes de repetir qualquer operação.
3. Iniciar HTTPS/Discovery, confirmar `READY` em modo `controlled` e iniciar
   Monitoring.
4. Com a sessão de `security-admin`, obter o seu UUID em `GET /api/v1/auth/me`
   e o ETag em `GET /api/v1/admin/users/{user_id}/roles`. Para cada um dos cinco
   papéis operacionais, usar o `PUT /api/v1/admin/users/{user_id}/roles/{role}`
   com a mesma sessão, origem HTTPS, CSRF e `If-Match`. Usar a cada passo o ETag
   devolvido pelo pedido anterior. Confirmar os seis papéis por GET.
5. Recarregar o portal para atualizar os módulos visíveis na sessão existente.

### Validação operacional em DEV — 2 de dezembro de 2026

A migração foi confirmada em `b12e01a7230`. As primeiras tentativas recusaram
por falta de b12b e da sua dependência histórica na instalação. O manifesto
inclui ambos para que a validação do pacote detete essa omissão antes da janela.

A API confirmou os seis papéis de `security-admin` na mesma sessão e o acesso
aos cinco módulos. As atribuições de `operator` permaneceram iguais. HTTPS
respondeu HTTP 200, Discovery ficou `READY` em modo `controlled` e Monitoring
ficou ativo. Os checks 8283 e 8284 ao ecEng devolveram `connected` em 1 ms cada,
com resultados persistidos, sockets fechados e zero reservas pendentes ou
incertas.
