# Usar o alias SSH de uma ficha no Windows

Na ficha, guarda o mesmo alias que já funciona com o OpenSSH no Windows.
Clica em **Copiar comando** e cola-o num terminal desse computador. O
OpenSSH usa a configuração e as chaves locais, normalmente em
`%USERPROFILE%\.ssh\config` e `%USERPROFILE%\.ssh`. O LiveNet guarda
apenas o alias no Inventário.

## Instalar «Abrir SSH»

Copia [Install-LiveNetSsh.ps1](../../scripts/windows/Install-LiveNetSsh.ps1)
para o Windows de administração. Abre o Windows PowerShell 5.1 nativo
com a conta que usa os aliases e executa, na pasta da cópia:

```powershell
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\Install-LiveNetSsh.ps1
```

O instalador valida o OpenSSH nativo, compila e testa o lançador local e
regista o protocolo `livenet-ssh:` em `HKCU\Software\Classes`.
O executável fica em `%LOCALAPPDATA%\LiveNet\SshLauncher`. A instalação
é por utilizador e dispensa elevação.

No portal, abre uma ficha com um alias válido. Junto de **Copiar
comando**, expande **Lançador SSH no Windows** e assinala **Já instalei
o lançador neste computador**. Aparece **Abrir SSH**. A confirmação
fica neste navegador e nesta origem do portal. Clica em **Abrir SSH**
e aceita o pedido do navegador para abrir a aplicação externa.

O lançador recebe apenas `livenet-ssh:<alias>`. Aceita uma letra ASCII
ou dígito no início e até 252 letras ASCII, dígitos, pontos, hífen ou
underscore adicionais. Recusa argumentos extra e URIs com barras,
escapes, query ou fragmentos. Abre o OpenSSH nativo num terminal com
um único argumento e as configurações e chaves do utilizador Windows.
Aceita pedidos do navegador quando reconheceres o link e o destino,
pois o registo do protocolo é partilhado pelas páginas desse navegador.
O servidor LiveNet guarda apenas o alias.

### Testar no Windows antes de publicar o frontend

Depois de instalar, cria uma página local com o mesmo tipo de ligação
do portal. Introduz um alias que já funciona com o teu `ssh`.

```powershell
$target = Read-Host 'Alias SSH autorizado'
if ($target -cnotmatch '\A[A-Za-z0-9][A-Za-z0-9._-]{0,252}\z') { throw 'Alias invalido' }
$testPage = Join-Path $env:TEMP 'livenet-ssh-test.html'
Set-Content -LiteralPath $testPage -Encoding ASCII -Value ('<!doctype html><meta charset="utf-8"><a href="livenet-ssh:{0}">Abrir SSH</a>' -f $target)
Start-Process $testPage
```

Clica na ligação e confirma que aparece um terminal e a sessão abre
com a configuração habitual. Termina a sessão com `exit`. O teste do
botão no portal usa a mesma sequência numa ficha quando DEV servir
esta revisão.

### Remover

Desmarca a opção do lançador nas origens do portal onde a ativaste e
executa com a mesma conta Windows:

```powershell
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\Install-LiveNetSsh.ps1 -Uninstall
```

O comando retira o registo do protocolo e o executável. **Copiar
comando** continua disponível.

## Escrita em instalações existentes

Antes de publicar esta versão numa instalação existente, usar o comando
`grant-inventory-details --config <configuração-administrativa>` do
instalador versionado. O comando concede ao runtime apenas
`UPDATE(attributes)` em `inventory.resources`, com verificação da
instância e das revisões. O instalador de raiz inclui o privilégio.
Os novos campos usam o JSON já existente e dispensam migração.
