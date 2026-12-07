# Instalar LiveNet em livenet-staging

Executar só na VM STAGING `10.10.77.115`, a partir do artefacto S3 revisto.
Verificar DNS e rotas dentro da LAN. Não criar encaminhamento WAN nem reutilizar
a base, as chaves ou os ficheiros privados de DEV.

## 1. Dependências e configuração

Instalar `python3.12-venv postgresql-16 postgresql-contrib nftables openssl jq`
com apt, e disponibilizar Node 24.13.x para o build. Copiar o código revisto para
`/opt/livenet-staging`, sob custódia root e sem ficheiros privados.

```bash
cd /opt/livenet-staging
python3.12 -m venv .venv
.venv/bin/pip install --only-binary=:all: --require-hashes -r backend/requirements-container.lock
(cd frontend && npm ci && npm run build)
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin livenet-web-staging
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin livenet-monitor-staging
sudo install -d -m 0755 /etc/livenet-staging /etc/livenet-staging/tls /var/lib/livenet-staging
sudo install -d -m 0700 /etc/livenet-staging/private /var/lib/livenet-staging/install
sudo install -d -m 0700 -o livenet-web-staging -g livenet-web-staging /var/lib/livenet-staging/web
```

Na instância PostgreSQL 16 `main`, configurar UTF-8, escuta em `127.0.0.1:5432`,
TLS com certificado que inclua SAN IP `127.0.0.1`, e HBA com
`hostssl livenet_v2_staging all 127.0.0.1/32 scram-sha-256` seguido de
`host livenet_v2_staging all 127.0.0.1/32 reject` antes de regras genéricas.
Manter o socket Unix local para a administração PostgreSQL. Colocar a CA em
`/etc/livenet-staging/tls/postgres-ca.crt`. Usar certificados próprios, com
a chave PostgreSQL legível apenas pela identidade PostgreSQL. Criar uma
identidade administrativa desta instância e a base vazia:

```bash
sudo -u postgres createuser --superuser --pwprompt livenet_staging_admin
sudo -u postgres createdb --encoding=UTF8 --template=template0 -O livenet_staging_admin livenet_v2_staging
sudo -u postgres psql -At -c 'SELECT system_identifier FROM pg_control_system()'
```

Em shell root, definir `cfg=/etc/livenet-staging` e `umask 077`. Usar
[installation.example.json](installation.example.json) em
`$cfg/private/installation.json`, substituir o SID e guardar a password
administrativa no ficheiro indicado, por edição local privada. Gerar passwords
distintas para migrator, runtime e worker, e uma chave CSRF. Guardar a password
do worker inicialmente em `$cfg/private/worker.password`.

```bash
cfg=/etc/livenet-staging
umask 077
for role in migrator runtime worker; do openssl rand -hex 32 >"$cfg/private/$role.password"; done
openssl rand -hex 32 >"$cfg/web.csrf"
chown livenet-web-staging:livenet-web-staging "$cfg/web.csrf"
install -o livenet-web-staging -g livenet-web-staging -m 0400 "$cfg/private/runtime.password" "$cfg/web.runtime"
install -o livenet-monitor-staging -g livenet-monitor-staging -m 0400 "$cfg/private/worker.password" "$cfg/monitoring.password"
jq '.state_dir="/var/lib/livenet-staging/web" | .password_files.runtime="/etc/livenet-staging/web.runtime"' \
  "$cfg/private/installation.json" >"$cfg/web.json"
chown livenet-web-staging:livenet-web-staging "$cfg/web.json"
```

Colocar o certificado HTTPS para `livenet-staging.ppmatrix.com` em
`tls/server.crt`, a CA em `tls/https-ca.crt` e a chave `tls/server.key`
com dono `livenet-web-staging` e modo 0400. Validar a CA nos clientes LAN.
Confirmar que `network-online.target` e `postgresql@16-main.service` são os
alvos corretos na VM.

### TLS PostgreSQL nas unidades

O portal e o Monitoring usam SCRAM para autenticação e validam o servidor
PostgreSQL com `sslmode=verify-full` e a CA de `database.ca_file`. Os
drop-ins apontam `PGSSLCERT` e `PGSSLKEY` para caminhos inexistentes
num diretório vazio sob custódia de root. Assim o libpq não procura um
certificado ou uma chave cliente nos caminhos por omissão. O passo 3 cria
o diretório `/etc/livenet-staging/tls/no-client-cert`, com dono
`root:root` e modo `0755`. Deixar o diretório vazio, incluindo os
caminhos `postgresql.crt` e `postgresql.key`.

Estas variáveis são aplicadas pelas unidades, incluindo nos comandos de
pré-arranque. Os comandos administrativos executados em shell, incluindo
`grant-inventory-map`, correram com a configuração PostgreSQL normal
de STAGING, sem definir `PGSSLCERT` ou `PGSSLKEY`.

## 2. Base vazia, migrações e primeira conta

Em shell root em `/opt/livenet-staging`:

```bash
export PYTHONPATH=/opt/livenet-staging/backend
py=/opt/livenet-staging/.venv/bin/python
config=/etc/livenet-staging/private/installation.json
stage() { "$py" -B -m installation.staging --config "$config" "$@"; }
"$py" -B -m installation.rbac_upgrade --check-package
for phase in provision migrate grants prepare-storage migrate-storage storage-grants rbac-administration; do
  stage "$phase" || exit 1
done
```

Confirmar `d003a01a7230/b12d01a7230` antes de criar a conta. Em shell
root, definir `approval_ref` para a referência real da autorização. O bloco
prepara o envelope local, com validade UTC de 30 minutos, e aplica o bootstrap.

```bash
authority="$cfg/private/bootstrap-authority.json"
"$py" -B - "$config" "$authority" "${approval_ref:?referência de autorização obrigatória}" <<'PYCODE'
import json, os, sys
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
from installation.security_bootstrap import PURPOSE, local_host
config, out, ref = sys.argv[1:]
raw = Path(config).read_bytes()
value = json.loads(raw)
assert value["environment"] == "STAGING"
now = datetime.now(timezone.utc)
with open(out, "x") as f:
    json.dump(dict(version=1, purpose=PURPOSE, operation_id=str(uuid4()),
        operation_reference=ref, environment="STAGING", database=value["database"]["name"],
        system_identifier=value["database"]["system_identifier"], admin_role=value["roles"]["admin"],
        uid=os.getuid(), host=local_host(), config_sha256=sha256(raw).hexdigest(),
        not_before=now.isoformat(), expires_at=(now+timedelta(minutes=30)).isoformat()), f)
PYCODE
digest=$(sha256sum "$authority" | cut -d' ' -f1)
"$py" -B -m installation bootstrap-security-admin --config "$config" \
  --authority-file "$authority" --authority-sha256 "$digest" --confirm-first-security-admin
"$py" -B -m installation.rbac_upgrade --config "$config"
stage --password-file "$cfg/private/worker.password" worker-profile
```

O resultado final é `d003a01a7230/b12e01a7230`. Usar a credencial privada
indicada pelo bootstrap para entrar pela LAN. Na sessão criada, fazer
`GET /api/v1/auth/me` para obter o UUID próprio, e
`GET /api/v1/admin/users/{UUID}/roles` para obter o ETag. Fazer
`PUT /api/v1/admin/users/{UUID}/roles/{role}` para cada um de
`inventory_reader inventory_editor monitoring_reader monitoring_editor
monitoring_operator`, com origem HTTPS, CSRF, corpo `{}` e ETag atualizado da
resposta anterior. Confirmar os seis papéis por GET na mesma sessão.

**Retoma:** ler as duas tabelas `public.alembic_version` e
`public.alembic_security_version` e consultar o journal em
`/var/lib/livenet-staging/install`. Em `d002/b12b`, prosseguir pelos grants
e storage apenas onde ainda faltam. `prepare-storage` cria os schemas e as
roles técnicas; se já existir preparação íntegra, seguir para
`migrate-storage`. Em `d003/b12c`, completar `storage-grants` antes de
`rbac-administration`. Em `d003/b12d`, verificar o selo de bootstrap antes
de criar a conta ou avançar. A revisão b12e exige o selo e a conta ativa.
Confirmar resultados incertos antes de repetir qualquer passo. Para um
`uncertain.json` do storage usar `reconcile_storage`; de bootstrap usar
`bootstrap-security-admin --reconcile` com envelope vigente para a mesma
operação. Para as fases padrão usar `installation reconcile`.
Não usar `alembic upgrade head`, stamp ou a cabeça histórica f067.

## 3. Portal pausado e ativação de rede

Instalar `services.env.example` como `$cfg/services.env` e confirmar
`LIVENET_LAN_CIDR` com o segmento autorizado. Instalar
`discovery.example.json` como `$cfg/discovery.json`, dono
`livenet-web-staging`, modo 0400. Criar `$cfg/network.json` com o mesmo
dono e modo, `version: 1`, `mode: blocked`, um novo UUID persistente
`host_id` e `discovery_namespace: null`.

```bash
d=infra/dedicated/staging
install -m 0644 "$d/services.env.example" "$cfg/services.env"
install -m 0644 "$d/"*.service /etc/systemd/system/
(
  set -eu
  no_client="$cfg/tls/no-client-cert"
  test ! -L "$no_client"
  install -d -o root -g root -m 0755 "$no_client"
  contents=$(find "$no_client" -mindepth 1 -maxdepth 1 -printf x -quit)
  test -z "$contents"
  for unit in livenet-staging-web.service livenet-staging-monitoring.service; do
    install -d -o root -g root -m 0755 "/etc/systemd/system/$unit.d"
    install -o root -g root -m 0644 "$d/$unit.d/20-postgres-client-tls.conf" \
      "/etc/systemd/system/$unit.d/20-postgres-client-tls.conf"
  done
) || exit 1
systemd-analyze verify livenet-staging-web.service livenet-staging-monitoring.service
systemctl daemon-reload
systemctl start livenet-staging-web.service
curl --cacert "$cfg/tls/https-ca.crt" -fsS https://livenet-staging.ppmatrix.com/api/v1/health
```

Validar login e portal enquanto Discovery está bloqueado. Para passar a
`controlled`, parar o portal, editar `network.json` mantendo o UUID e
colocando `mode: controlled` e `discovery_namespace: staging`. Aplicar a
política dos ficheiros como administrador:

```bash
systemctl stop livenet-staging-web.service
stage --network-config "$cfg/network.json" --discovery-config "$cfg/discovery.json" enable-network
systemctl start livenet-staging-web.service
```

Confirmar Discovery `READY`. Criar no Inventário o recurso e identificador
IPv4 ecEng em namespace `staging` e criar um check TCP 443 inicialmente
desabilitado. Em `targets.json`, root-owned e legível pelos dois serviços,
colocar exatamente o UUID do check, namespace, `10.10.77.160` e `443`:

```json
[{"id":"<UUID-do-check>","namespace":"staging","ipv4":"10.10.77.160","port":443}]
```

Criar `monitoring.json`, dono `livenet-monitor-staging`, modo 0400.
Usar `version: 1`, `environment: STAGING`, o mesmo objeto `database` e
`host_id` da configuração, `worker_role: livenet_monitoring_worker`,
`password_file: /etc/livenet-staging/monitoring.password` e
`allowed_checks_file: /etc/livenet-staging/targets.json`. Reiniciar o
portal para carregar a lista partilhada e confirmar Discovery `READY`.
Habilitar o check pela API ou pelo portal, e só então arrancar Monitoring.

```bash
systemctl start livenet-staging-monitoring.service
nft -s list table inet livenet_staging_ingress
nft -s list table inet livenet_monitoring_staging_egress
systemctl enable livenet-staging-web.service livenet-staging-monitoring.service
```

Confirmar o acesso de uma origem LAN permitida, ausência de exposição externa,
os CIDRs, a regra nftables para o UID efetivo e dois resultados ecEng antes
de considerar concluído o piloto. Em falha ou resultado incerto, manter
reservas e journal, consultar `journalctl -b -u livenet-staging-web.service -u
livenet-staging-monitoring.service` e seguir a recuperação existente antes
de voltar a admitir tráfego.

## 4. Validar o Mapa do Inventário numa instalação existente

Publicar o backend e o build do frontend da mesma revisão, mantendo os
ficheiros em `/etc/livenet-staging`. Com a revisão atualizada, aplicar o
privilégio de leitura em shell administrativo na VM:

```bash
cd /opt/livenet-staging
sudo env PYTHONPATH=/opt/livenet-staging/backend .venv/bin/python -B -m installation \
  grant-inventory-map --config /etc/livenet-staging/private/installation.json
```

O comando deve devolver `CONFIRMED`. Instalações novas recebem o mesmo
`SELECT` na fase `grants`. Após o procedimento normal de publicação e
reposição controlada do portal, abrir **Inventário → Mapa**. Confirmar:

- Sem relação vigente e legível, aparece «Alojamento por confirmar». A ficha
  do ecEng abre pelo painel. Se o ecEng ainda estiver ausente, criá-lo
  conforme o passo 3, usando o Inventário de STAGING.
- Com uma relação vigente, o alojador aparece acima de «Aloja» e do ecEng.
  Tab e Enter permitem selecionar e abrir cada ficha. A 390 px de largura,
  o painel fica abaixo do mapa.
- Com `monitoring_reader`, comparar endpoint TCP, disponibilidade, frescura
  e hora com a ficha. Sem essa role, confirmar acesso às fichas e ausência
  dos dados de Monitoring. Abrir o mapa consulta dados existentes.

### Registar o alojamento confirmado

Identificar os UUIDs do **alojador** e do **ecEng** nas fichas de STAGING.
Confirmar a associação na fonte que gere o alojamento, por exemplo na
configuração do hipervisor ou do runtime. Anotar o método, a referência
consultada e quem confirmou. A coincidência de IP ou de tipo de recurso
não comprova alojamento.

Numa sessão `psql` administrativa já ligada à base de STAGING, definir
`host_id`, `eceng_id`, `confirmed_by`, `method` e `reference` com
`\set`, usando os valores verificados e referências sem segredos. Rever
relações vigentes antes de inserir. O registo aplica-se a partir da confirmação:

```sql
BEGIN;
SELECT source_resource_id, valid_from, valid_until
FROM inventory.resource_relations
WHERE relation_type = 'hosts' AND target_resource_id = :'eceng_id'::uuid
  AND valid_from <= now() AND (valid_until IS NULL OR valid_until > now());
-- Se já existir uma relação vigente, rever antes de prosseguir.
INSERT INTO inventory.resource_relations
  (id, source_resource_id, target_resource_id, relation_type, source_type,
   source_instance, evidence, valid_from)
SELECT gen_random_uuid(), :'host_id'::uuid, :'eceng_id'::uuid, 'hosts', 'manual',
       :'confirmed_by', jsonb_build_object('method', :'method'::text,
         'reference', :'reference'::text, 'confirmed_at', statement_timestamp()),
       statement_timestamp()
WHERE NOT EXISTS (
  SELECT 1 FROM inventory.resource_relations
  WHERE relation_type = 'hosts' AND source_resource_id = :'host_id'::uuid
    AND target_resource_id = :'eceng_id'::uuid
    AND valid_from <= now() AND (valid_until IS NULL OR valid_until > now())
)
RETURNING id;
COMMIT;
```

Voltar ao mapa e confirmar a direção «alojador → ecEng». Se o alojamento
mudar, encerrar a vigência anterior com `valid_until` e registar a nova
associação com a respetiva proveniência.

## 5. Piloto de leitura Proxmox para eceng-final

O portal consulta apenas o estado atual da VM QEMU associada ao UUID da ficha.
A associação fica num ficheiro local administrado por root e é independente
das relações de alojamento. A recolha ocorre ao abrir a ficha ou ao selecionar
a VM no Mapa. O botão de atualização repete a leitura. A hora apresentada é
a hora da recolha pelo LiveNet. Em caso de erro aparece «Dados Proxmox
indisponíveis», sem deduzir o estado da VM de uma falha de ligação.

### Atualização incremental da VM 106 a partir de `5e23560`

Exportar pelo SHA do commit do piloto e verificar o SHA-256 após cada
transferência pela progbox, PC e STAGING. Preparar o backend e executar
`npm ci && npm run build` na pasta `frontend` da mesma extração.
Confirmar que o lock Python coincide com o instalado e reutilizar
`/opt/livenet-staging/.venv`. Guardar cópia da árvore instalada e do
`services.env` antes da publicação.

Nesta atualização, usar a base existente e o `SELECT` já aplicado para
o Mapa. As unidades e os drop-ins PostgreSQL instalados continuam a ser
usados. Os drop-ins incluídos no arquivo documentam a configuração de
referência para instalações novas. A única adição à configuração
operacional é `LIVENET_PROXMOX_CONFIG`, após preparar o piloto abaixo.

Na janela de publicação, deixar terminar os trabalhos Discovery e confirmar
a ausência de operações incertas. Parar primeiro
`livenet-staging-monitoring.service` e confirmar a drenagem e a ausência
de reservas pendentes ou incertas. Parar
`livenet-staging-web.service`, publicar o código e o build nos caminhos
instalados e arrancar primeiro o portal. Confirmar HTTPS e Discovery
`READY` em modo `controlled` antes de iniciar Monitoring. PostgreSQL
permanece em execução. Em caso de falha, drenar novamente, restaurar a
árvore e o `services.env` anteriores e usar a mesma ordem de arranque.

### Token Proxmox e configuração privada

1. Em **Datacenter → Permissions → Users**, criar um utilizador dedicado
   no realm `pve`, sem grupos com permissões herdadas. Em **Roles**,
   criar uma role dedicada com apenas `VM.Audit`.
2. Em **API Tokens**, criar um token desse utilizador com **Privilege
   Separation** ativa. Guardar o valor apresentado uma única vez num local
   privado para o instalar na VM.
3. Em **Permissions**, adicionar uma permissão do utilizador e outra do
   token, ambas com a role dedicada e o caminho exato `/vms/108`.
   Confirmar que as permissões efetivas do token incluem apenas
   `VM.Audit` nesse caminho. O endpoint usado é
   `GET /api2/json/nodes/pve02/qemu/108/status/current`.
   [Guia de permissões e tokens Proxmox](https://pve.proxmox.com/pve-docs/pve-admin-guide.pdf#page=401)
   [Permissão exigida pelo endpoint](https://raw.githubusercontent.com/proxmox/qemu-server/master/src/PVE/API2/Qemu.pm)
4. Na VM STAGING, criar `/etc/livenet-staging/proxmox` com dono
   `root:livenet-web-staging` e modo `0750`. Guardar a CA que valida
   o certificado HTTPS do Proxmox como `ca.crt`, com dono
   `root:livenet-web-staging` e modo `0640`. Guardar só o valor do token
   em `token`, com dono `livenet-web-staging` e modo `0400`. Guardar
   `pilot.json` com dono `root:livenet-web-staging` e modo `0640`,
   ajustando os valores entre `<…>` no exemplo seguinte. Usar o UUID da ficha
   **eceng-final** em STAGING. O hostname HTTPS tem de corresponder ao
   certificado apresentado pelo Proxmox.

   ```json
   {
     "resource_id": "<UUID da ficha eceng-final em STAGING>",
     "origin": "https://<nome DNS interno do pve02>:8006",
     "node": "pve02",
     "vmid": 108,
     "ca_file": "/etc/livenet-staging/proxmox/ca.crt",
     "token_id": "<utilizador>@pve!<nome do token>",
     "token_secret_file": "/etc/livenet-staging/proxmox/token"
   }
   ```

5. Acrescentar ao `/etc/livenet-staging/services.env`
   `LIVENET_PROXMOX_CONFIG=/etc/livenet-staging/proxmox/pilot.json`.
   Confirmar que o portal chega à API Proxmox pela LAN na porta 8006.
   O cliente valida TLS e aplica um timeout de socket de três segundos.
   Os ficheiros reais ficam fora do Git.

### Registar pve02 → Aloja → eceng-final

Confirmar no Proxmox que a VM QEMU 108 é **eceng-final** e está alojada
em **pve02**. Obter os UUIDs de ambos no Inventário de STAGING. A relação
existente **eceng-final → Aloja → ecEng** permanece como está. A nova
relação tem como alvo a VM, cujo UUID também identifica a ficha no piloto.

Em `psql` administrativo na base de STAGING, definir `pve02_id`,
`vm_id`, `confirmed_by` e `reference` com `\set`. Usar a referência
verificada da VM e do nó, sem credenciais. O bloco é idempotente para um
alojamento vigente. Sem linha em `RETURNING`, rever a relação existente
mostrada pelo primeiro `SELECT`. Se apontar para outro alojador,
confirmar a discrepância antes de alterar o histórico.

```sql
BEGIN;
SET LOCAL lock_timeout = '3s';
LOCK TABLE inventory.resource_relations IN SHARE ROW EXCLUSIVE MODE;
SELECT source_resource_id, valid_from
FROM inventory.resource_relations
WHERE relation_type = 'hosts' AND target_resource_id = :'vm_id'::uuid
  AND valid_from <= now() AND (valid_until IS NULL OR valid_until > now());

INSERT INTO inventory.resource_relations
  (id, source_resource_id, target_resource_id, relation_type, source_type,
   source_instance, evidence, valid_from)
SELECT gen_random_uuid(), :'pve02_id'::uuid, :'vm_id'::uuid, 'hosts', 'manual',
       :'confirmed_by', jsonb_build_object('method', 'Proxmox',
         'reference', :'reference'::text, 'confirmed_at', statement_timestamp()),
       statement_timestamp()
WHERE NOT EXISTS (
  SELECT 1 FROM inventory.resource_relations
  WHERE relation_type = 'hosts' AND target_resource_id = :'vm_id'::uuid
    AND valid_from <= now() AND (valid_until IS NULL OR valid_until > now())
)
RETURNING id;
COMMIT;
```

Com uma conta que possa ler a ficha da VM, comparar estado, CPU, memória
e hora da recolha com o Proxmox. No Mapa, selecionar
**pve02 → eceng-final → ecEng** e abrir cada ficha. Na seleção do ecEng,
confirmar que a disponibilidade continua a vir do check TCP
`10.10.77.160:443`.

## 6. Aprovar VMs QEMU do cluster pelo portal

O portal consulta `GET /api2/json/cluster/resources?type=vm` para listar
as VMs QEMU e os contentores LXC que o token consegue ler. Os modelos
(templates) são contados à parte. Os filtros de tipo e nó no portal só
alteram a lista apresentada. Uma associação conhecida ausente da resposta
é assinalada e conserva o seu alojamento. A API não indica se omitiu outros
convidados. A lista de nós é uma consulta separada, com outras permissões.
`existing_vms` identifica fichas do piloto, sem limitar os VMIDs listados.
O detalhe de métricas continua a usar a consulta de estado QEMU.
[Endpoint de inventário e ACL no código Proxmox](https://raw.githubusercontent.com/proxmox/pve-manager/master/PVE/API2/Cluster.pm)

Em **Datacenter → Permissions**, criar ou reutilizar uma role que contenha
apenas `VM.Audit`. Para ler todos os convidados do cluster, atribuir essa
role em `/vms` com **Propagate**. Para ler um grupo delimitado, colocar os
convidados num *resource pool* dedicado e atribuir a role em
`/pool/<id-do-pool>`, com **Propagate**. Com token de privilégios
separados, atribuir no mesmo âmbito ao utilizador e ao token. As permissões
efetivas são a intersecção das duas atribuições. Preservar a CA, a origem
HTTPS e o ficheiro privado do token.
[Guia de permissões e tokens Proxmox](https://pve.proxmox.com/pve-docs/pve-admin-guide.pdf)

1. Preparar o backend e o frontend da mesma revisão usando a publicação
   incremental do passo 5. Conservar o ficheiro antigo para reversão.
   A configuração do piloto atual continua a servir a ficha 108. Para
   ativar a importação, preparar um `cluster.json` no mesmo diretório
   privado e atualizar `LIVENET_PROXMOX_CONFIG` para apontar para ele.
2. Conservar `origin`, `ca_file`, `token_id` e `token_secret_file` do
   `pilot.json`. Substituir `resource_id`, `vmid` e `node` pelos campos
   abaixo. Indicar o UUID da ficha **eceng-final** e o UUID da ficha
   existente de **pve02**, ambos no Inventário de STAGING. Se já existir
   ficha da segunda VM ou de outro nó, indicar também o UUID confirmado.
   O `cluster_id` é um identificador local estável. Não o alterar com a
   rotação do token, mudança da origem HTTPS ou migração de uma VM.

   ```json
   {
     "cluster_id": "homelab",
     "origin": "https://<nome DNS interno>:8006",
     "ca_file": "/etc/livenet-staging/proxmox/ca.crt",
     "token_id": "<identificador administrativo do token de leitura>",
     "token_secret_file": "/etc/livenet-staging/proxmox/token",
     "existing_vms": { "108": "<UUID existente de eceng-final>" },
     "existing_nodes": { "pve02": "<UUID existente de pve02>" }
   }
   ```

3. Com a revisão atualizada, em shell administrativo na VM STAGING,
   aplicar o perfil de escrita de relações antes da primeira aprovação.
   Reutiliza-se o esquema existente. O perfil é separado das permissões
   de leitura do Mapa.

   ```bash
   cd /opt/livenet-staging
   sudo env PYTHONPATH=/opt/livenet-staging/backend .venv/bin/python -B -m installation \
     grant-proxmox-import --config /etc/livenet-staging/private/installation.json
   ```

4. Em **Inventário → Consultar Proxmox**, confirmar que uma conta
   `inventory_reader` pode consultar a lista. Com `inventory_editor`,
   selecionar as entradas a aprovar. Para cada primeira associação,
   escolher **Criar ficha nova** ou confirmar o UUID da ficha existente,
   incluindo a VM 108. O nome sugere fichas, mas a consulta de inventário
   Proxmox não fornece um IP do convidado verificado. Em caso de dúvida,
   confirmar o UUID na ficha e no histórico da Descoberta.
   Usar **Aprovar topologia e entradas** para confirmar até 20 entradas
   em conjunto. A aprovação reconfirma os convidados e os seus nós no
   Proxmox. Nas consultas seguintes, o portal reutiliza as identidades
   já registadas. Se o nó mudar, aprovar a atualização. Uma relação manual
   divergente só termina mediante confirmação explícita na revisão.
   Confirmar que 108 conserva a ficha, as métricas, a relação
   **eceng-final → ecEng** e o check TCP existente.

5. Abrir **Ver no Mapa** no resultado da aprovação da segunda VM e
   confirmar o alojador. O acesso pelo Mapa do Inventário continua a
   mostrar **pve02 → eceng-final → ecEng** quando as relações estiverem
   registadas. Um conflito com uma
   relação manual fica pendente de revisão. O importador só encerra
   alojamentos anteriores registados por ele para o mesmo cluster.

A identidade da VM é o par **cluster + VMID**. O nome da ficha existente
é preservado. Uma coincidência de nomes pede uma associação explícita
pelo UUID na configuração. A localização atual das métricas segue o nó
devolvido pela lista do cluster. Para atualizar o alojamento registado
após uma migração, voltar a aprovar o candidato. Uma falha da API
interrompe a aprovação antes de alterar o Inventário.

### Atualizar a VM 106 com os UUIDs confirmados

Exportar o commit da importação com `git archive --format=tar.gz --prefix=tree/`
e verificar o SHA-256 em cada transferência. Extrair o arquivo para um
diretório temporário. Na extração, executar `npm ci && npm run build` em
`tree/frontend`. Usar o backend e o build dessa mesma extração.

Os comandos seguintes pressupõem a revisão anterior do piloto já instalada,
`LIVENET_PROXMOX_CONFIG` a apontar para `pilot.json`, e um shell Bash
administrativo na VM 106. Definir `release` para o caminho absoluto da
pasta `tree` extraída e com o build pronto. A conversão mantém o nome do
ficheiro privado, a sua propriedade e permissões, bem como a origem, a CA
e as referências da credencial. A VM 108 e o nó pve02 são as únicas
associações antigas predefinidas nesta configuração. A segunda VM será
identificada mais tarde pelo respetivo VMID.

```bash
read -rp 'Caminho absoluto da pasta tree, com o build pronto: ' release
(
  set -euo pipefail
  live=/opt/livenet-staging
  previous=/opt/livenet-staging.before-proxmox-import
  cfg=/etc/livenet-staging
  installation="$cfg/private/installation.json"
  pilot="$cfg/proxmox/pilot.json"
  prior_config="$pilot.before-proxmox-import"
  web=livenet-staging-web.service
  mon=livenet-staging-monitoring.service

  test "$(hostname -s)" = livenet-staging
  test -d "$live"
  test ! -L "$live"
  test ! -e "$previous"
  test ! -L "$previous"
  test -f "$pilot"
  test ! -L "$pilot"
  test ! -e "$prior_config"
  test ! -L "$prior_config"
  test -f "$release/frontend/dist/index.html"
  jq -e '.environment == "STAGING" and .https.bind == "10.10.77.115"' "$installation" >/dev/null
  jq -e '.mode == "controlled"' "$cfg/network.json" >/dev/null
  grep -Fxq "LIVENET_PROXMOX_CONFIG=$pilot" "$cfg/services.env"
  jq -e '.origin == "https://10.10.77.52:8006" and .vmid == 108 and .node == "pve02"
    and .resource_id == "41cb31c1-19c0-45c0-9c50-25292cc7dec3"' "$pilot" >/dev/null
  systemctl is-active --quiet postgresql@16-main.service

  db=$(jq -er '.database.name' "$installation")
  port=$(jq -er '.database.port' "$installation")
  idle() {
    test "$(runuser -u postgres -- psql -XAtq -v ON_ERROR_STOP=1 \
      -h /var/run/postgresql -p "$port" -d "$db" -c "
      SELECT NOT EXISTS (SELECT FROM discovery.jobs
                         WHERE status IN ('queued','running','cancelling'))
         AND NOT EXISTS (SELECT FROM network_control.operations
                         WHERE status IN ($1));")" = t
  }

  next=$(mktemp -d /opt/livenet-staging.next.XXXXXXXX)
  cmp "$live/backend/requirements-container.lock" "$release/backend/requirements-container.lock"
  tar -C "$release" --exclude='./frontend/node_modules' -cf - . | tar -xf - -C "$next"
  cp -a "$live/.venv" "$next/.venv"
  chown -R root:root "$next"
  chmod 0755 "$next"

  cp -a "$pilot" "$prior_config"
  candidate_config=$(mktemp "$cfg/proxmox/.cluster.XXXXXXXX")
  cp --preserve=all "$pilot" "$candidate_config"
  jq 'del(.resource_id, .vmid, .node)
    | . + {
      cluster_id: "homelab",
      existing_vms: {"108": "41cb31c1-19c0-45c0-9c50-25292cc7dec3"},
      existing_nodes: {"pve02": "6d45db8a-967e-40f2-8873-97e15776a7ff"}
    }' "$pilot" > "$candidate_config"

  idle "'uncertain'"
  systemctl stop "$mon"
  test "$(systemctl show -p MainPID --value "$mon")" = 0
  idle "'reserved','in_flight','uncertain'"
  systemctl stop "$web"

  mv -T "$live" "$previous"
  mv -T "$next" "$live"
  mv -T "$candidate_config" "$pilot"

  systemctl start "$web"
  curl --noproxy '*' --cacert "$cfg/tls/https-ca.crt" -fsS \
    https://livenet-staging.ppmatrix.com/api/v1/health
  systemctl start "$mon"
  systemctl is-active --quiet "$web"
  systemctl is-active --quiet "$mon"

  # Aplicar apenas depois de confirmar o arranque com a nova revisão.
  cd "$live"
  env PYTHONPATH="$live/backend" .venv/bin/python -B -m installation \
    grant-proxmox-import --config "$installation"
)
```

Não iniciar trabalhos Discovery durante a janela. Se a reposição dos
serviços falhar após a troca da árvore, usar o bloco seguinte. Se a
drenagem falhar, preservar as reservas e parar a reversão. O bloco mantém
a base e o histórico de Monitoring e guarda a árvore retirada num
diretório separado. Se o grant de importação já tiver sido confirmado,
o privilégio permanece na base, mesmo com a revisão anterior restaurada.

```bash
(
  set -euo pipefail
  live=/opt/livenet-staging
  previous=/opt/livenet-staging.before-proxmox-import
  cfg=/etc/livenet-staging
  installation="$cfg/private/installation.json"
  pilot="$cfg/proxmox/pilot.json"
  prior_config="$pilot.before-proxmox-import"
  web=livenet-staging-web.service
  mon=livenet-staging-monitoring.service

  test "$(hostname -s)" = livenet-staging
  test -d "$previous"
  test -f "$prior_config"
  systemctl stop "$mon"
  test "$(systemctl show -p MainPID --value "$mon")" = 0
  test "$(runuser -u postgres -- psql -XAtq -v ON_ERROR_STOP=1 \
    -h /var/run/postgresql -p "$(jq -er '.database.port' "$installation")" \
    -d "$(jq -er '.database.name' "$installation")" -c "
      SELECT NOT EXISTS (SELECT FROM discovery.jobs
                         WHERE status IN ('queued','running','cancelling'))
         AND NOT EXISTS (SELECT FROM network_control.operations
                         WHERE status IN ('reserved','in_flight','uncertain'));")" = t
  systemctl stop "$web"

  failed=$(mktemp -d /opt/livenet-staging.failed.XXXXXXXX)
  if test -e "$live"; then mv -T "$live" "$failed/tree"; fi
  mv -T "$previous" "$live"
  restored=$(mktemp "$cfg/proxmox/.pilot.XXXXXXXX")
  cp --preserve=all "$prior_config" "$restored"
  mv -T "$restored" "$pilot"

  systemctl reset-failed "$web" "$mon"
  systemctl start "$web"
  curl --noproxy '*' --cacert "$cfg/tls/https-ca.crt" -fsS \
    https://livenet-staging.ppmatrix.com/api/v1/health
  systemctl start "$mon"
  systemctl is-active --quiet "$web"
  systemctl is-active --quiet "$mon"
)
```

Esta conversão preserva as associações do piloto. Para alargar a lista,
usar o âmbito de leitura propagado ou o *resource pool* descrito acima.
Associar as novas fichas existentes na revisão do portal, incluindo as
dos nós já inventariados.

Validar com **Inventário → Consultar Proxmox**. Comparar a lista do Inventário
antes e depois de apenas consultar os candidatos. Aprovar 108 e confirmar
a ficha `41cb31c1-19c0-45c0-9c50-25292cc7dec3` com métricas e alojamento
`6d45db8a-967e-40f2-8873-97e15776a7ff`. Aprovar a segunda VM, abrir a ficha
e **Ver no Mapa** e confirmar o alojador. Repetir ambas as aprovações e
confirmar que as fichas mantêm os UUIDs e que o mapa não ganhou relações
duplicadas. Verificar no Mapa do ecEng a relação **eceng-final → ecEng** e o
check TCP `10.10.77.160:443`.

## 7. Registar a rede ppmatrix no Mapa

Publicar primeiro a revisão e confirmar HTTPS, Discovery e Monitoring.
Esta revisão reutiliza o esquema e o `SELECT` já instalados. Não há
migrações, grants, dependências ou configuração novos. Depois do arranque,
procurar as fichas existentes no Inventário e reutilizar os UUIDs confirmados.
Em STAGING, `pve02` é `6d45db8a-967e-40f2-8873-97e15776a7ff` e
`eceng-final` é `41cb31c1-19c0-45c0-9c50-25292cc7dec3`.
Se faltar a ficha **ppmatrix**, criá-la com o tipo **Rede** pelo portal.
Para os restantes recursos, criar ficha só após confirmar que ainda não
existe. O **PC Windows** é um host físico com UUID próprio. A VM **progbox**
conserva a sua ficha e só aparece ligada se tiver relações registadas.

Confirmar a ligação do cluster Proxmox, TensorCore, PC Windows e NAS
Synology à rede ppmatrix e a pertença de pve01 e pve02 ao cluster.
Registar esses factos pelos UUIDs de STAGING. Em `psql` administrativo,
definir `network_id`, `cluster_id`, `tensor_id`, `windows_id`, `nas_id`,
`pve01_id`, `pve02_id`, `confirmed_by` e `reference` com `\set`.
Usar como referência a fonte verificada, sem credenciais. Antes de
confirmar o `COMMIT`, comparar os nomes e tipos e rever as relações
inseridas. Perante um UUID ambíguo ou um tipo diferente do esperado,
rever as fichas com `ROLLBACK` antes de prosseguir.

```sql
BEGIN;
SET LOCAL lock_timeout = '3s';
LOCK TABLE inventory.resource_relations IN SHARE ROW EXCLUSIVE MODE;
SELECT id, display_name, resource_type
FROM inventory.resources
WHERE id IN (:'network_id'::uuid, :'cluster_id'::uuid, :'tensor_id'::uuid,
            :'windows_id'::uuid, :'nas_id'::uuid, :'pve01_id'::uuid, :'pve02_id'::uuid)
ORDER BY display_name;

WITH confirmed(source_id, target_id, kind, source_type, target_type) AS (
  VALUES
    (:'cluster_id'::uuid, :'network_id'::uuid, 'connected_to', 'cluster', 'network'),
    (:'tensor_id'::uuid,  :'network_id'::uuid, 'connected_to', 'physical_host', 'network'),
    (:'windows_id'::uuid, :'network_id'::uuid, 'connected_to', 'physical_host', 'network'),
    (:'nas_id'::uuid,     :'network_id'::uuid, 'connected_to', 'storage_device', 'network'),
    (:'pve01_id'::uuid,   :'cluster_id'::uuid, 'member_of', 'physical_host', 'cluster'),
    (:'pve02_id'::uuid,   :'cluster_id'::uuid, 'member_of', 'physical_host', 'cluster')
)
INSERT INTO inventory.resource_relations
  (id, source_resource_id, target_resource_id, relation_type, source_type,
   source_instance, evidence, valid_from)
SELECT gen_random_uuid(), link.source_id, link.target_id, link.kind, 'manual',
       :'confirmed_by', jsonb_build_object('reference', :'reference'::text,
         'confirmed_at', statement_timestamp()), statement_timestamp()
FROM confirmed AS link
JOIN inventory.resources AS source ON source.id = link.source_id
  AND source.resource_type = link.source_type AND source.archived_at IS NULL
JOIN inventory.resources AS target ON target.id = link.target_id
  AND target.resource_type = link.target_type AND target.archived_at IS NULL
WHERE NOT EXISTS (
  SELECT 1 FROM inventory.resource_relations AS existing
  WHERE existing.relation_type = link.kind
    AND (existing.valid_until IS NULL OR existing.valid_until > now())
    AND (
      (existing.source_resource_id, existing.target_resource_id) = (link.source_id, link.target_id)
      OR (link.kind = 'connected_to'
          AND (existing.source_resource_id, existing.target_resource_id) = (link.target_id, link.source_id))
    )
)
RETURNING id, source_resource_id, target_resource_id, relation_type;
-- Guardar apenas os IDs devolvidos e rever o resultado antes de executar COMMIT;
```

As relações `hosts` existentes continuam a representar os ramos
**pve01 → cloudflare** e **pve02 → eceng-final → ecEng**. Abrir o Mapa e
confirmar ppmatrix no topo, as quatro ligações, os membros do cluster
e os alojamentos. Se a conta não puder ler um extremo da relação, essa
ligação fica fora da árvore. As fichas visíveis sem relações no mapa
podem ser abertas em **Recursos sem relações no mapa**.

O rollback de código do deploy conserva a base. Durante o registo, usar
`ROLLBACK` se a transação ainda estiver aberta. Se já tiver sido confirmada,
usar os IDs devolvidos nesta execução para encerrar apenas essas relações
e preservar o histórico. Em `psql`, definir `new_relation_ids` com
`\set` para um array PostgreSQL de UUIDs, rever as linhas e confirmar
a transação apenas depois de conferir o resultado.

```sql
BEGIN;
UPDATE inventory.resource_relations
SET valid_until = statement_timestamp(), updated_at = statement_timestamp()
WHERE id = ANY (:'new_relation_ids'::uuid[])
  AND source_type = 'manual' AND relation_type IN ('connected_to', 'member_of')
  AND valid_until IS NULL AND valid_from < statement_timestamp()
RETURNING id, source_resource_id, target_resource_id, relation_type;
-- Conferir e executar COMMIT; ou ROLLBACK;
```

As fichas e as relações `hosts` ficam preservadas. Se for necessário
retirar uma ficha criada só para esta entrega, verificar primeiro se
passou a ter outras referências.

## 8. Configurar a Descoberta no portal

Para disponibilizar a edição na instalação controlada existente, usar o
instalador da revisão a publicar e a configuração administrativa da VM:

```bash
candidate=/caminho/para/a/revisao-candidata
PYTHONPATH="$candidate/backend" /opt/livenet-staging/.venv/bin/python -B -m installation \
  install-discovery-portal --config /etc/livenet-staging/private/installation.json
```

Definir `candidate` com o caminho absoluto da árvore candidata
antes de executar o comando. A aplicação requer que a Descoberta esteja
sem execuções ativas e sem reservas pendentes ou incertas. Esperar
`CONFIRMED` antes de publicar o backend e o frontend. O procedimento
mantém as revisões Alembic e a autorização original de Monitoring.

Em **Administração → Âmbito da Descoberta**, indicar as redes privadas e
as portas autorizadas por rede. Para consultar uma `/24` inteira, definir
pelo menos **254 alvos por execução**. Depois, em **Descoberta**, selecionar
a rede e **Rede inteira** ou **Intervalo IPv4**. O progresso e os candidatos
são apresentados numa só execução. Para uma rede inteira, ajustar também o
timeout por ligação e a duração máxima para o número de portas em uso.

## 9. Âmbito de Monitoring por rede e portas

Publicar primeiro a revisão que reconhece o novo âmbito. A publicação
mantém o piloto em execução com a fronteira existente. Para a alteração
aprovada em STAGING, executar na sessão administrativa da VM:

```bash
sudo bash -eu <<'SH'
exec 9>/run/lock/livenet-staging-deploy.lock
flock -xn 9
base=/etc/livenet-staging
root=/opt/livenet-staging
systemctl stop livenet-staging-monitoring.service
cd "$root"
env PYTHONPATH="$root/backend" "$root/.venv/bin/python" -B -m installation.staging \
  --config "$base/private/installation.json" --network-config "$base/network.json" \
  --discovery-config "$base/discovery.json" --targets-file "$base/targets.json" \
  --allow 10.10.77.0/24=22 --allow 10.10.77.160/32=443 install-monitoring-scope
systemctl start livenet-staging-monitoring.service
systemctl is-active livenet-staging-web.service livenet-staging-monitoring.service
nft -s list table inet livenet_monitoring_staging_egress
SH
```

Cada execução recebe a lista completa de pares `--allow` do namespace.
Para acrescentar um par, incluir também todos os pares atualmente autorizados.

O instalador exige o worker parado, ausência de trabalhos ativos e
reservas pendentes ou incertas, o perfil de Descoberta já confirmado
e a fronteira conhecida. Compara a tabela de saída com o âmbito atualmente persistido ou com o
candidato. Valida e aplica a alteração nftables apenas à tabela dedicada.
Confirma-a no kernel antes de confirmar a transação PostgreSQL. Preserva o check
legado, a porta local de PostgreSQL, as autorizações por check e toda
a política de Descoberta. Não executar o antigo `enable-network`
para esta alteração, pois esse comando inicializa toda a política.

Se houver falha, manter o worker parado. Quando a tabela observada e
o estado SQL corresponderem ao estado inicial ou ao candidato
aprovado, repetir o mesmo comando permite concluir uma instalação
interrompida. Uma divergência exige revisão antes de arrancar o
worker. Confirmar novo resultado do ecEng e fecho do socket. O
primeiro check SSH é habilitado mais tarde no portal pelo utilizador.

### Autorizar uma porta TCP nova pelo portal

Antes de publicar a revisão que inclui **Authorize and enable**, copiar
as duas unidades a partir do commit candidato para um diretório na VM.
O pacote habitual contém o backend e o frontend. Na VM, instalar as
unidades dessa cópia e ativar o socket local:

```bash
read -rp 'Diretório com as duas unidades da revisão candidata: ' units
sudo install -m 0644 "$units/livenet-staging-monitoring-scope.socket" \
  "$units/livenet-staging-monitoring-scope@.service" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now livenet-staging-monitoring-scope.socket
```

Publicar pelo fluxo habitual. O portal deteta o socket ao arrancar.

Em **New TCP check**, a ação requer os papéis **Security admin**,
**Inventory editor**, **Monitoring editor** e **Monitoring operator**.
O IPv4 tem de estar ativo no recurso e dentro de uma rede já autorizada
de Monitoring. Confirmar o destino mostrado no formulário.

O aplicador acrescenta apenas o par IPv4 `/32` e porta TCP, verifica a tabela
nftables do worker e confirma a transação do controlador antes de a API
autorizar o check e o ativar. Nesta operação o worker continua em execução.
Em caso de falha, os checks ficam no estado anterior. Se a atualização tiver
sido interrompida entre nftables e o commit SQL, repetir a confirmação do
mesmo par permite reconciliar os dois estados. Uma divergência da firewall
exige verificar a tabela dedicada antes de repetir.
