export class ApiError extends Error {
  constructor(public readonly status: number, public readonly code: string, public readonly details?: unknown) {
    super('API request failed.');
    this.name = 'ApiError';
  }
}

export function isAbort(error: unknown): boolean {
  // DOMException may come from a different browser realm than Error.
  return isRecord(error) && error.name === 'AbortError';
}

export function errorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) return 'The request could not be completed.';
  if (error.code === 'invalid_origin' || error.code === 'https_required') {
    return 'Use the authorized HTTPS address to access LiveNet.';
  }
  if (error.code === 'invalid_csrf') return 'The security token expired or is invalid. Try again.';
  if (error.code === 'invalid_credentials') return 'Invalid username or password.';
  if (error.status === 401) return 'Your session has ended. Sign in again.';
  if (error.status === 403) return 'You do not have permission to access this content.';
  if (error.status === 404) return 'Resource not found or inaccessible.';
  if (error.code === 'discovery_invalid_range') return 'Enter a valid IPv4 range with the start address before the end address.';
  if (error.code === 'discovery_out_of_scope') return 'The target is outside the authorized network or includes its network or broadcast address.';
  if (error.code === 'discovery_job_timeout_too_short') return 'The time limit is too short for the entire network. Adjust the limits in Administration or select a range.';
  if (error.code === 'discovery_target_limit') return 'The range exceeds the target limit per run. Narrow the range or adjust the limit in Administration.';
  if (error.code === 'discovery_policy_busy') return 'Wait for Discovery runs and reservations to finish.';
  if (error.code === 'discovery_policy_invalid') return 'Review the private IPv4 networks, TCP ports, and run limits.';
  if (error.code === 'discovery_busy') return 'The run limit has been reached. Wait or cancel a run.';
  if (error.code === 'discovery_not_configured') return 'An administrator must authorize networks for Discovery.';
  if (error.code === 'discovery_not_ready') return 'Discovery is not ready. Check its operational status before starting another run.';
  if (error.code === 'discovery_matches_review') return 'Potential matches exist. Return to Discovery and review the candidate before confirming a separate resource.';
  if (error.code === 'version_conflict') return 'The resource changed while you were editing. Your entries are still in the form. Cancel and review the latest version before editing again.';
  if (error.code === 'resource_archived') return 'Archived resources cannot be edited.';
  if (error.code === 'network_link_changed') return 'The link changed while you were editing. Review the current links before saving.';
  if (error.code === 'network_link_scheduled') return 'A link to this network is already scheduled.';
  if (error.code === 'network_link_read_only') return 'The link is managed by another integration.';
  if (error.code === 'inactive_network_link') return 'The resource and selected network must both be active.';
  if (error.code === 'invalid_ipv4') return 'Enter a valid decimal IPv4 address without a subnet mask or port.';
  if (error.code === 'invalid_namespace') return 'Enter a lowercase namespace without spaces.';
  if (error.code === 'identifier_conflict') return 'A matching association exists. Review it before confirming.';
  if (error.code === 'conflict_changed') return 'Matching associations have changed. Review them again before confirming.';
  if (error.code === 'identifier_read_only') return 'Only manual associations can be closed here.';
  if (error.code === 'temporal_conflict') return 'The event order could not be confirmed. Contact the administrator.';
  if (error.code === 'check_must_be_disabled') return 'Disable the check before editing its configuration. The check will stay disabled after saving.';
  if (error.code === 'identifier_closed') return 'The IPv4 association is closed or closing. Select an active association.';
  if (error.code === 'idempotency_conflict') return 'The request key is already associated with another action. Check the current status.';
  if (error.code === 'check_already_configured') return 'A check already exists for this target. Review it under Availability.';
  if (error.code === 'target_authorization_required') return 'This IP and port still need authorization for the resource. Authorize the target in the check form or contact a Monitoring operator.';
  if (error.code === 'target_outside_scope') return 'This IP or port is outside the Monitoring network scope. Verify the target or contact the administrator.';
  if (error.code === 'target_authorization_paused') return 'Authorization is unavailable while the controller is paused.';
  if (error.code === 'monitoring_scope_apply_unavailable') return 'The Monitoring firewall service is unavailable. The check was not enabled.';
  if (error.code === 'monitoring_scope_firewall_failed') return 'Could not apply the worker firewall rule. The check was not enabled.';
  if (error.code === 'monitoring_scope_firewall_diverged') return 'The worker firewall does not match the Monitoring policy. The check was not enabled.';
  if (error.code === 'monitoring_scope_apply_failed') return 'Could not confirm the Monitoring policy update. The check was not enabled.';
  if (error.code === 'target_authorization_unavailable') return 'Authorization through the portal is unavailable in this installation.';
  if (error.code === 'target_not_allowed') return 'The target or resource is not authorized for this check.';
  if (error.code === 'invalid_host') return 'Select an active physical host or VM you can access.';
  if (error.code === 'hosting_cycle') return 'This assignment would create a hosting cycle. Select another host.';
  if (error.code === 'hosting_conflict') return 'This hosting assignment cannot be changed in this form. Check the resource details.';
  if (error.code === 'invalid_image') return 'Choose a valid still JPEG, PNG or WebP image up to 768 KiB and 4096 pixels per side.';
  if (error.status === 413) return 'The request is too large.';
  if (error.status === 429) return 'Too many attempts. Wait before trying again.';
  if (error.code === 'network_error') return 'Could not reach the server. Check your connection.';
  if (error.code === 'invalid_response') return 'The server returned an unexpected response.';
  if (error.status >= 500) return 'The service is unavailable. Try again later.';
  return 'The request could not be completed. Check your entries and try again.';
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
  const form = options.body instanceof FormData;
  if (options.body !== undefined && !form) headers['Content-Type'] = 'application/json';
  let response: Response;
  try {
    response = await fetch(url, {
      method, headers, credentials: 'include', cache: 'no-store', redirect: 'error',
      signal: options.signal,
      ...(options.body === undefined ? {} : { body: form ? options.body as FormData : JSON.stringify(options.body) }),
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
