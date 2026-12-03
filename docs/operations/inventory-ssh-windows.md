# Usar o alias SSH de uma ficha no Windows

Na ficha, guarda o mesmo alias que já funciona com o OpenSSH no Windows.
Clica em **Copiar comando** e cola-o num terminal desse computador. O
OpenSSH usa a configuração e as chaves locais, normalmente em
`%USERPROFILE%\.ssh\config` e `%USERPROFILE%\.ssh`. O LiveNet guarda
apenas o alias no Inventário.

## Requisito para «Abrir SSH»

O Windows precisa de um lançador local registado para um protocolo
dedicado, reconhecido pelo navegador. A configuração mínima é um
manipulador registado para o utilizador do Windows, associado a um
executável local de confiança. O manipulador deve aceitar apenas um
destino, validar o alias após descodificar o URI e chamar o `ssh.exe` do
Windows com o alias como argumento separado. O formato aceite pelo
LiveNet começa com uma letra ou dígito e admite apenas letras ASCII,
dígitos, pontos, hífen e underscore. A confirmação de abertura fica no
navegador e o lançamento parte de um clique explícito.

O botão fica por disponibilizar até se confirmar esse mecanismo no
computador de administração.

## Escrita em instalações existentes

Antes de publicar esta versão numa instalação existente, usar o comando
`grant-inventory-details --config <configuração-administrativa>` do
instalador versionado. O comando concede ao runtime apenas
`UPDATE(attributes)` em `inventory.resources`, com verificação da
instância e das revisões. O instalador de raiz inclui o privilégio.
Os novos campos usam o JSON já existente e dispensam migração.
