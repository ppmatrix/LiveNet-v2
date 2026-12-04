export class ApiError extends Error {
  constructor(public readonly status: number, public readonly code: string, public readonly details?: unknown) {
    super('Pedido à API não concluído.');
    this.name = 'ApiError';
  }
}

export function isAbort(error: unknown): boolean {
  // DOMException may come from a different browser realm than Error.
  return isRecord(error) && error.name === 'AbortError';
}

export function errorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) return 'Não foi possível concluir o pedido.';
  if (error.code === 'invalid_origin' || error.code === 'https_required') {
    return 'O acesso requer a origem HTTPS autorizada. Verifique o endereço da aplicação.';
  }
  if (error.code === 'invalid_csrf') return 'A proteção do pedido expirou ou é inválida. Tente novamente.';
  if (error.code === 'invalid_credentials') return 'Nome de utilizador ou palavra-passe inválidos.';
  if (error.status === 401) return 'A sessão terminou. Inicie sessão novamente.';
  if (error.status === 403) return 'Não tem permissão para aceder a este conteúdo.';
  if (error.status === 404) return 'Recurso não encontrado ou não acessível.';
  if (error.code === 'discovery_invalid_range') return 'Indique um intervalo IPv4 válido, com o primeiro endereço antes do último.';
  if (error.code === 'discovery_out_of_scope') return 'O alvo está fora da rede autorizada ou inclui o endereço de rede ou broadcast.';
  if (error.code === 'discovery_job_timeout_too_short') return 'O prazo global é insuficiente para a rede inteira. Atualize os limites em Administração ou selecione um intervalo.';
  if (error.code === 'discovery_target_limit') return 'O intervalo excede o limite de alvos por execução. Reduza o intervalo ou ajuste o limite em Administração.';
  if (error.code === 'discovery_policy_busy') return 'Aguarde que as execuções e reservas da Descoberta terminem.';
  if (error.code === 'discovery_policy_invalid') return 'Reveja as redes IPv4 privadas, as portas TCP e os limites de execução.';
  if (error.code === 'discovery_busy') return 'O limite de execuções foi atingido. Aguarde ou cancele uma execução.';
  if (error.code === 'discovery_not_configured') return 'A Descoberta precisa de redes autorizadas pelo administrador.';
  if (error.code === 'discovery_not_ready') return 'A Descoberta não está pronta para executar. Consulte o estado operacional antes de iniciar outro pedido.';
  if (error.code === 'discovery_matches_review') return 'Existem possíveis correspondências. Volte à Descoberta e reveja o candidato antes de confirmar um recurso distinto.';
  if (error.code === 'version_conflict') return 'O recurso foi alterado entretanto. Os seus valores foram mantidos. Cancele para consultar a versão atual antes de voltar a editar.';
  if (error.code === 'resource_archived') return 'Este recurso está arquivado e não pode ser editado.';
  if (error.code === 'network_link_changed') return 'A ligação mudou entretanto. Consulte as ligações atuais antes de guardar.';
  if (error.code === 'network_link_scheduled') return 'Já existe uma ligação futura a esta rede.';
  if (error.code === 'network_link_read_only') return 'A ligação pertence a outra integração.';
  if (error.code === 'inactive_network_link') return 'O recurso e a rede selecionada têm de estar ativos.';
  if (error.code === 'invalid_ipv4') return 'Indique um endereço IPv4 decimal válido, sem máscara ou porta.';
  if (error.code === 'invalid_namespace') return 'Indique um namespace explícito em minúsculas, sem espaços.';
  if (error.code === 'identifier_conflict') return 'Existe uma associação coincidente. Reveja-a antes de confirmar.';
  if (error.code === 'conflict_changed') return 'As associações coincidentes mudaram. Reveja novamente antes de confirmar.';
  if (error.code === 'identifier_read_only') return 'Apenas associações manuais podem ser encerradas aqui.';
  if (error.code === 'temporal_conflict') return 'A ordem temporal não pôde ser confirmada. Consulte o administrador.';
  if (error.code === 'check_must_be_disabled') return 'Desabilite o check antes de editar a configuração. A edição não habilita o check.';
  if (error.code === 'identifier_closed') return 'A associação IPv4 está encerrada ou em encerramento. Selecione uma associação válida.';
  if (error.code === 'idempotency_conflict') return 'A chave do pedido já corresponde a outra ação. Consulte o estado atual.';
  if (error.code === 'check_already_configured') return 'Já existe um check para este destino. Consulte a configuração atual em Disponibilidade.';
  if (error.code === 'target_authorization_required') return 'Falta autorizar este IP e porta para o recurso. Use a autorização no formulário do check ou peça a um operador de Monitoring.';
  if (error.code === 'target_outside_scope') return 'Este IP ou porta está fora do âmbito de rede de Monitoring. Confirme o destino ou contacte o administrador.';
  if (error.code === 'target_authorization_paused') return 'A autorização está indisponível enquanto o controlador estiver pausado.';
  if (error.code === 'target_authorization_unavailable') return 'A autorização pelo portal ainda não está disponível nesta instalação.';
  if (error.code === 'target_not_allowed') return 'O alvo ou recurso não está autorizado para habilitação.';
  if (error.status === 429) return 'Demasiadas tentativas. Aguarde antes de tentar novamente.';
  if (error.code === 'network_error') return 'Não foi possível contactar o servidor. Verifique a ligação.';
  if (error.code === 'invalid_response') return 'O servidor devolveu uma resposta incompatível.';
  if (error.status >= 500) return 'O serviço está indisponível. Tente novamente mais tarde.';
  return 'Não foi possível concluir o pedido. Verifique os dados e tente novamente.';
}

export function apiUrl(path: string, base = import.meta.env.VITE_API_BASE_URL || '/api/v1'): URL {
  try {
    const url = new URL(base.replace(/\/$/, '') + path, window.location.origin);
    if (window.location.protocol !== 'https:' || url.protocol !== 'https:'
        || url.origin !== window.location.origin || url.username || url.password
        || url.hash || url.search) throw new Error();
    return url;
  } catch {
    throw new ApiError(0, 'https_required');
  }
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'PUT';
  body?: unknown;
  csrf?: string;
  signal?: AbortSignal;
  query?: URLSearchParams;
  idempotencyKey?: string;
  ifMatch?: string;
}

export async function request(path: string, options: RequestOptions = {}): Promise<unknown> {
  const url = apiUrl(path);
  if (options.query) url.search = options.query.toString();
  const headers: Record<string, string> = { Accept: 'application/json' };
  const method = options.method || 'GET';
  if (method !== 'GET') {
    if (!options.csrf) throw new ApiError(403, 'invalid_csrf');
    headers['X-CSRF-Token'] = options.csrf;
    if(options.idempotencyKey)headers['Idempotency-Key']=options.idempotencyKey;
    if(options.ifMatch)headers['If-Match']=options.ifMatch;
  }
  if (options.body !== undefined) headers['Content-Type'] = 'application/json';
  let response: Response;
  try {
    response = await fetch(url, {
      method, headers, credentials: 'include', cache: 'no-store', redirect: 'error',
      signal: options.signal,
      ...(options.body === undefined ? {} : { body: JSON.stringify(options.body) }),
    });
  } catch (error) {
    if (isAbort(error)) throw error;
    throw new ApiError(0, 'network_error');
  }
  let data: unknown;
  if (response.status !== 204) {
    try { data = await response.json(); }
    catch { throw new ApiError(response.ok ? 0 : response.status, 'invalid_response'); }
  }
  if (!response.ok) {
    const code = isRecord(data) && isRecord(data.error) && typeof data.error.code === 'string'
      ? data.error.code : 'http_error';
    // Never display backend messages, response bodies or request credentials.
    throw new ApiError(response.status, code, isRecord(data) ? data.details : undefined);
  }
  return data;
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function invalidResponse(): never { throw new ApiError(0, 'invalid_response'); }
