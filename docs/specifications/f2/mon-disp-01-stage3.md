# MON-DISP-01 — Etapa 3: controlador comum isolado

Data: 2026-11-19 UTC. Baseline: `a933648efc546259a5ae276b9e43c9da156d9d62`.
Referências preservadas: [contrato](mon-disp-01.md) e
[entrega de persistência](mon-disp-01-stage2.md).

Estado: biblioteca isolada; não integrada nem ativada. Nenhuma factory, CLI,
worker Discovery, endpoint Inventory ou configuração operacional foi alterado.
Não existe scheduler/executor TCP Monitoring, nem implementação de socket real.

## Interfaces públicas

| Módulo/interface | Responsabilidade |
| --- | --- |
| network_control.store.PostgresStore | transações curtas com budgets SQL, deteção conservadora de COMMIT incerto e leituras independentes |
| Controller.claim_monitoring(check) | T1 de uma ocorrência já devida; não agenda nem itera checks |
| Controller.reserve_discovery(job, endpoint, authority) | reserva comum; exige a futura autoridade transitória original C-E, não apenas job running |
| Controller.execute(permit, factory) | consumo local único, T2 confirmado, execução pelo adapter confiado e T3 após fecho |
| Controller.guard() / fence() | revalidação cooperativa e fencing local irreversível; não libertam capacidade |
| Controller.settle(operation) | drenagem local explícita e persistência idempotente; nunca inicia socket ou reconstrói direitos |
| Controller.pending_operations() | UUIDs de evidências locais pendentes; não entrega permissões |
| BarrierCoordinator.begin_close / finish_close | C1, encaminhamento explícito para owners locais conhecidos e C2 após drenagem |
| PostgresStore.recover(plan, identity, verifier) | recuperação administrativa com prova física e confirmação independente do recibo |
| LocalProcessVerifier.prove_dead(identity) | prova Linux conservadora, sem sinais ou intervenção em processos |

Endpoint é `(namespace, IPv4, porta)`. Permit é opaco: identidade local ligada a
run, reserva, instância, epoch, revisão, geração e sequência; não serializável,
não copiável e não aceite por outro controlador. A biblioteca rejeita uso após
mudança do PID local, incluindo herança por fork. Uma nova instância não importa
reservas como permissões. Entradas resolvidas são removidas da memória; repetir
execute com a mesma permissão continua a ser recusado.

O adapter fornece uma factory de conexões novas, com instalação/role previamente
fixadas e credenciais fora desta biblioteca. Nunca reutilizar a sessão de
liderança para confirmação. PostgresStore usa transações independentes e leituras
READ ONLY; conexões AUTOCOMMIT são recusadas antes de executar a operação.
Budgets predefinidos de statement 5 s, lock 1 s e idle transaction 5 s.
A seleção administrativa da base/SID continua responsabilidade da instalação.

## T1/T2/T3

1. T1 escreve ocorrência, sequência e reserva atomicamente. Só depois de COMMIT
   reconhecido e confirmação independente de estado/bindings/autoridade se
   publica Permit. Falha ou COMMIT incerto não publica direito.
2. execute obtém a exclusão da entrada e consome definitivamente o direito
   antes de T2. T2 faz o CAS SQL. COMMIT reconhecido é seguido de confirmação e
   nova leitura de autoridade imediatamente antes do handoff ao adapter.
3. O adapter de Discovery tem de consumir a autorização original C-E com o UUID
   da operação e endpoint. Não há implementação substituta baseada em SELECT.
4. A factory e o connect são chamados no máximo uma vez. O socket é fechado em
   finally. Só closed=True, com callbacks quiescentes, permite T3/libertação.
5. T3 mantém payload e UUID originais. COMMIT incerto nunca repete connect;
   settle pode repetir apenas a persistência idempotente desse mesmo resultado,
   confirmando depois o recibo numa transação independente.

Qualquer falha incerta de execução ou drenagem faz fencing local. Não existe
unfence automático. Outros direitos recebem cancelamento cooperativo; as reservas
ficam ocupadas até haver prova. Se a escrita de uncertain também falhar, os
estados reserved/in_flight continuam abrangidos pelos índices de exclusividade.
Um T1 cuja resposta se perdeu pode ser inspecionado e drenado pelo UUID local,
mas nunca convertido numa permissão. Ausência da linha não prova rollback
enquanto o backend original puder confirmar COMMIT: a drenagem exige também
confirmar que essa sessão terminou. PID reutilizado bloqueia conservadoramente.
Após reinício só recuperação administrativa.

## Fecho físico, liderança e deadlines

OwnedSocket é um protocolo de adapter confiado, não um socket concreto.
connect recebe RunContext com deadline monotónico absoluto e Event de
cancelamento; deve respeitar ambos sem reiniciar timeout. close tem de revogar
permanentemente a possibilidade de connect e quiescer todos os callbacks.

O controlador conserva exclusão da entrada durante factory/connect/close/T3.
Cancelamento sinaliza o Event sem esperar por essa exclusão. Drenagem tem espera
finita e falha operation_busy se a execução ainda conserva capacidade. Fecho
falhado mantém incerteza. Factory que falhe sem devolver um handle nunca permite
atestar no_socket_created, mesmo que nenhum connect tenha sido observado.

A liderança/geração/barreira são verificadas em SQL e novamente antes do handoff.
O adapter deverá chamar guard em heartbeats e sinais de perda de liderança; esta
biblioteca não cria threads ou polling de fundo. Perda detetada impede novos
inícios e sinaliza cancelamento. Não existe atomicidade OS/COMMIT: a janela após
última leitura é limitada pelo guard, deadline e protocolo C1/C2. Não se promete
interromper código de adapter que ignore cancelamento ou prazo; nesse caso a
capacidade não é libertada e C2 permanece bloqueado.

## C1/C2 e recuperação

C1 é confirmado independentemente e mantém a associação temporalmente aberta.
C2 enumera reservas por resolver e pede settle apenas aos controladores locais
explicitamente registados. Owner desconhecido bloqueia; não há adoção remota,
TTL, heartbeat como prova de morte ou serviço RPC implícito.

C2 só é escrito após drenagem e nova consulta sem pendências; a função SQL volta
a verificar sob os locks próprios. A reserva persiste durante a janela T2/factory,
logo C2 não pode confirmar antes de inutilizar esse direito. Após COMMIT C2,
a barreira impede novas admissões/inícios e nenhum owner drenado conserva socket
ou callback autorizado. COMMIT incerto de C1/C2 não é anunciado como sucesso;
inspeção/repetição explícita e idempotente resolve o estado sem probe.

LocalProcessVerifier exige host_id local previamente fixado e procfs do mesmo
host/namespace PID do executor. Boot diferente ou start_ticks diferente provam que o processo original não
existe. PID ausente num procfs legível exige ainda ESRCH de pidfd_open, sem
enviar sinais; um PID ocultado por hidepid/LSM não é presumido morto. Estado ilegível,
formato ambíguo, host diferente e processo vivo/zombie são desconhecidos/vivos.
Não há sinais, kills ou prova por timeout. O contrato do executor proíbe filhos
ou callbacks destacados que sobrevivam ao owner com handles de rede.

SQL compara a prova com a identidade persistida e exige ausência da sessão
PostgreSQL anterior. Recovery não faz connect, não recria permissão e preserva
recibos idempotentes. COMMIT incerto mantém o estado por esclarecer até inspeção
ou repetição administrativa explícita; nunca autoriza nova tentativa de rede.

## Extensões delimitadas à persistência preparada

Sem nova revisão Alembic: d003/b12c ainda não foram aplicadas operacionalmente.
O SQL preparado de d003 recebe três funções READ ONLY:

- inspect_operation: somente operação da instância/domínio do caller; bindings,
  estado, autoridade atual e identificação do resultado, sem conceder direito.
- inspect_identifier: exige Inventory editor ativo no scope atualmente suportado;
  retorna barreira e referências mínimas às reservas para drenagem.
- inspect_recovery: apenas admin, recibo do plano para confirmação independente.

Grants opt-in explicitam EXECUTE por interface, SELECT apenas id/operation_id
nos resultados para o owner técnico e USAGE network_control para admin.
Não há grant genérico, acesso direto novo do runtime às tabelas de coordenação,
EXECUTE PUBLIC, mudança de ownership Inventory ou privilégio operacional aplicado.

## Validação e limites

Testes: `backend/tests/test_network_controller.py`, utilizando fixtures da Etapa 2.
PG16 descartável, fsync ligado, socket Unix privado, listen_addresses vazio,
identidade do cluster verificada antes dos fixtures e da paragem. Não há leitura
da configuração DEV. Sockets, clocks e procfs são simulados; uma guarda proíbe
sockets de deteção reais. Os testes de compatibilidade existentes também usam
PostgreSQL descartável ou doubles em memória.

Resultados finais:

- **40 passed** no módulo test_network_controller, em 24,85 s, após todos os
  reforços de segurança (pidfd, sessão T1 pendente e recusa de AUTOCOMMIT).
- **85 passed** nos módulos de persistência e regressão Inventory/Discovery na
  ronda alargada; incluem 33 testes da persistência da Etapa 2.
- São **125 casos distintos aprovados**, em execuções dirigidas, não uma execução
  única da suite completa. A ronda alargada teve uma expectativa incorreta no
  teste novo C1 incerto: SQL recusava corretamente com MON_IDENTIFIER_CLOSING;
  o teste foi corrigido e passou na repetição final do controlador.
- Sintaxe Python, whitespace de todos os novos ficheiros, referências documentais
  e ausência de alterações tracked/staged verificados. HEAD/origin/main mantidos
  na baseline. Sem commit ou push.

| Garantia | Evidência de teste |
| --- | --- |
| 10/1 combinado | 20 reservas concorrentes com um slot Monitoring ocupado; corrida pelo mesmo endpoint entre domínios |
| T1 | publicação só depois do retorno COMMIT e confirmação; leitura independente falhada não publica |
| T2 | falha antes/depois COMMIT real impede factory/connect; duas threads não consomem um Permit duas vezes |
| T3 | falha antes/depois COMMIT real resolve com payload original, um único connect |
| Direito transitório | copy/pickle, controlador novo, PID alterado e repetição recusados |
| Liderança | perda antes do início e durante socket simulado sinaliza cancelamento, sem libertação precoce |
| Fecho | falha close/factory mantém reserva; só ack físico permite libertar |
| C1/C2 | C1 antes do início, entre T2/factory e durante execução; C2 busy até quiescência; owner desconhecido permanece bloqueado |
| Recuperação | processo vivo/host desconhecido/estado ambíguo recusados; prova OS não ultrapassa sessão PG viva; repetição administrativa segura |
| C-E/INV-ID | autoridade Discovery usada uma vez; jobs/observações/decisões não alterados; regressões existentes dirigidas |

Esta etapa não demonstra I/O real, deadline de um socket concreto, integração do
journal C-E ou interoperabilidade entre processos operacionais. Demonstra o
protocolo com adapters simulados e transações PostgreSQL reais. Os adaptadores
futuros têm de cumprir a propriedade física, não apenas devolver closed=True.

## Proposta Etapa 4 — não iniciada

Adaptar cada tentativa Discovery ao orçamento comum, mantendo a autorização
transitória/journal C-E como pré-condição independente e anterior ao connect.
Binding administrativo explícito de namespace e rede; não inferir identidade da
observação. Sem replay após reinício, sem alteração do filtro INV-ID, nem tratar
recusa TCP como disponibilidade Monitoring. Testar o fluxo C-E completo com
sockets simulados, falhas de journal/COMMIT, saturação e recuperação. Preparar
cutover e rollback coerentes antes de qualquer autorização operacional.

Nenhuma integração, migration DEV, mudança de serviço, commit ou push é efetuada
pela Etapa 3. A passagem à Etapa 4 requer autorização separada.
