# Arranque automático em DEV na progbox

A sequência é Docker → contentor PostgreSQL → HTTPS e Discovery. Em paralelo, a unidade de saída verifica ou repõe a tabela nftables dedicada. O Monitoring aguarda ambas as unidades e volta a ler do kernel a tabela efetiva antes de iniciar o worker.

O comando de preparação verifica a base e as revisões. A unidade web só fica pronta após HTTP 200 com TLS validado e confirmação do líder Discovery `controlled` para o PID e boot atuais. O scheduler mantém as guardas SQL em cada admissão e a sandbox do worker continua a restringir os endereços. A unidade nftables mantém a tabela durante a paragem. Uma tabela presente mas diferente bloqueia o Monitoring e fica disponível para diagnóstico.

A unidade PostgreSQL inicia o contentor existente. Uma falha isolada do contentor após o arranque exige intervenção no Docker. As guardas SQL continuam a recusar novas admissões quando a base não responde.

Na paragem, o Monitoring recebe SIGTERM antes do portal e o portal termina antes do Docker. As unidades dão 60 segundos à paragem, com o fecho e a drenagem assegurados pelos processos existentes. No próximo arranque, um proprietário antigo só é fechado automaticamente se o processo e a sessão PostgreSQL anteriores estiverem terminados e as operações estiverem resolvidas. Um journal Discovery pendente ou reservas por resolver exigem a Recovery existente. Os reinícios por falha têm pausa de 10 segundos e no máximo três tentativas numa janela de cinco minutos.

## Instalação futura, numa janela autorizada

A instalação pressupõe o contentor `livenetv2-dev09b-querytrial-db-1`, o binding loopback existente, o certificado TLS vigente, o ambiente Python e código sob custódia root em `/opt/livenet/monitoring-pilot` e a configuração privada atualmente selecionada. Antes da mudança, guardar a configuração de lançamento do scope anterior e a versão publicada, confirmar HTTPS, Discovery e Monitoring, e verificar o contentor, os IPs, as rotas, a leitura da lista autorizada pelo portal e a tabela efetiva.

A partir da raiz do repositório, em Bash:

```sh
boot=infra/dedicated/monitoring-dev/boot
base=/opt/livenet/monitoring-pilot
sudo install -o root -g root -m 0644 backend/installation/dev_boot.py "$base/backend/installation/"
sudo install -o root -g root -m 0644 "$boot/egress.nft" /etc/livenet/monitoring-pilot/egress.nft
sudo install -o root -g root -m 0644 "$boot/"*.service /etc/systemd/system/
sudo install -d -o root -g root -m 0755 /etc/systemd/system/livenet-monitoring-continuous.service.d
sudo install -o root -g root -m 0644 "$boot/20-dev-boot.conf" /etc/systemd/system/livenet-monitoring-continuous.service.d/
sudo systemd-analyze verify /etc/systemd/system/livenet-dev-{postgres,web,monitoring-egress}.service /etc/systemd/system/livenet-monitoring-continuous.service
sudo systemctl daemon-reload
```

Conservar o valor publicado de `LIVENET_RELEASE_VERSION` em `/etc/livenet/monitoring-pilot/web-release.env` se estiver disponível. Esse ficheiro contém apenas o identificador público da versão.

Parar o Monitoring com `sudo systemctl stop livenet-monitoring-continuous.service`. Confirmar a drenagem, zero operações incertas ou pendentes e que não existem trabalhos ativos em Discovery. Enviar SIGTERM ao PID confirmado do servidor HTTPS/Discovery no scope anterior e aguardar o seu fim. O serviço novo valida e fecha o proprietário anterior quando a prova é suficiente.

```sh
sudo systemctl start livenet-dev-web.service
sudo systemctl start livenet-monitoring-continuous.service
systemctl status livenet-dev-{postgres,web,monitoring-egress}.service livenet-monitoring-continuous.service
sudo nft -s list table inet livenet_monitoring_dev_egress
```

Confirmar no portal HTTPS, Discovery `READY` em `controlled` e novos resultados normais do ecEng. Habilitar os serviços apenas após essas confirmações:

```sh
sudo systemctl enable livenet-dev-web.service livenet-monitoring-continuous.service
```

## Reversão

Desabilitar as duas unidades e parar primeiro o Monitoring. Verificar a drenagem e parar a unidade web. Com os processos e sessões anteriores encerrados, executar a recuperação de proprietário vazio com os mesmos dois caminhos privados usados por `ExecStartPre` da unidade web, como `paulo`. Se houver operações incertas, manter a contenção e usar a Recovery existente.

Retirar o drop-in `20-dev-boot.conf` e as três unidades dedicadas, recarregar systemd, restaurar o lançamento anterior de HTTPS/Discovery e verificar `READY` antes de voltar a arrancar o Monitoring. A reversão preserva o contentor em execução, o perfil PostgreSQL e a tabela nftables. O ficheiro de referência e o módulo de boot podem ser retirados depois de a reposição estar confirmada.

```sh
sudo systemctl disable livenet-monitoring-continuous.service livenet-dev-web.service
sudo systemctl stop livenet-monitoring-continuous.service
# Confirmar a drenagem antes de parar HTTPS/Discovery.
sudo systemctl stop livenet-dev-web.service
# Confirmar o encerramento e reconciliar apenas o proprietário Discovery vazio.
base=/opt/livenet/monitoring-pilot
cfg=/home/paulo/.local/state/livenet-v2-standard-dev/sec-rbac-02-20261120T154808Z/config
(cd "$base/backend" && sudo -u paulo "$base/.venv/bin/python" -B -m installation.dev_boot prepare-web \
  "$cfg/installation-monitoring-overview.json" "$cfg/network.json")
sudo systemctl stop livenet-dev-monitoring-egress.service livenet-dev-postgres.service
sudo rm /etc/systemd/system/livenet-monitoring-continuous.service.d/20-dev-boot.conf
sudo rm /etc/systemd/system/livenet-dev-{postgres,web,monitoring-egress}.service
sudo systemctl daemon-reload
# Definir release_version com o valor guardado do lançamento anterior, se existir.
sudo systemd-run --scope --unit=livenet-dev-admin-web /usr/bin/setsid --fork \
  /usr/sbin/runuser -u paulo -- /usr/bin/env PYTHONPATH="$base/backend" \
  LIVENET_DISCOVERY_CONFIG="$cfg/discovery.json" LIVENET_NETWORK_CONFIG="$cfg/network.json" \
  LIVENET_MONITORING_TARGETS=/etc/livenet/monitoring-pilot/targets.json \
  LIVENET_RELEASE_VERSION="${release_version:-}" \
  "$base/.venv/bin/python" -B -m installation serve --config "$cfg/installation-monitoring-overview.json"
# Aguardar HTTPS e Discovery READY antes de iniciar Monitoring.
sudo systemctl start livenet-monitoring-continuous.service
```

### Autorizar um check pelo portal

O perfil opcional `install-monitoring-portal --config <installation.json>`
instala as funções sobre a base Application `d003a01a7230` com o perfil
pilot já instalado. Aplicá-lo numa publicação autorizada, com a versão
correspondente do portal e do worker. Conserva a allowlist por UUID da
instalação, incluindo o check do ecEng. O perfil não inicia serviços,
não altera as autorizações de Discovery e não modifica a firewall.

O âmbito base do controlador e a tabela nftables do worker continuam a
limitar as ligações. A preparação de uma rede e portas adicionais é uma
decisão por instalação. Antes de ativar o perfil nesse âmbito, alinhar os
limites do controlador, da sandbox e da saída do worker, preservando a
política de Discovery configurada no portal. Se a instalação só permite
ecEng TCP 443, o portal não pode alargar esse limite. Dentro do âmbito
preparado, não é necessária configuração por equipamento.

Na ficha, abrir **Disponibilidade → Adicionar check TCP** e confirmar
a associação IPv4 e a porta. Quem tem `monitoring_editor` e
`inventory_editor` pode guardar desabilitado. Quem também tem
`monitoring_operator` pode escolher **Adicionar e ativar**, que grava
a autorização exata, o check e a habilitação na mesma transação.
Se o pedido falhar antes do COMMIT, nenhuma etapa fica gravada. Após
uma resposta incerta, consultar a lista de checks. Repetir para o mesmo
destino reutiliza a configuração correspondente sem criar um duplicado.

O atalho **Âmbito de Monitoring por rede e portas** abre em Administração
a política base do controlador para o namespace do IPv4 escolhido. É de
leitura. A preparação de redes e portas e das regras de saída é por
instalação. O scheduler só executa quando o check fica habilitado e reúne
as restantes condições e limites existentes.
