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
