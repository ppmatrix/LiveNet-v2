import { apiUrl, invalidResponse, isRecord, request } from './client';
import type { Resource, ResourceDetails, ResourcePage } from './contracts';
import { getCsrf } from './auth';

export interface ResourceInput extends ResourceDetails {
  display_name: string;
  resource_type: string;
  description: string | null;
  administrative_state: string;
}

export async function createResource(data: ResourceInput): Promise<Resource> {
  return parseResource(await request('/inventory/resources', { method: 'POST', body: data, csrf: await getCsrf() }));
}

export async function updateResource(id: string, data: ResourceInput, version: number, image?: File | null, hostedOn?: string | null): Promise<Resource> {
  const values = { ...data, row_version: version, hosted_on: hostedOn };
  let body: Record<string, unknown> | FormData = values;
  if (image !== undefined) {
    const form = new FormData();
    form.set('resource', JSON.stringify(values));
    if (image === null) form.set('remove_image', 'true');
    else form.set('image', image);
    body = form;
  }
  return parseResource(await request(resourcePath(id), { method: 'PATCH', body, csrf: await getCsrf() }));
}

function resourcePath(id: string) {
  return '/inventory/resources/' + encodeURIComponent(id);
}

export function resourceImageUrl(id: string) {
  return apiUrl(resourcePath(id) + '/image').href;
}

export function validResourceLink(value: string) {
  if (!/^https?:\/\/[^/?#@%]+(?:[/?#]|$)/i.test(value) || /[\s\\\u0000-\u001f\u007f]/u.test(value)) return false;
  try {
    const url = new URL(value);
    return Boolean(url.hostname) && !url.username && !url.password;
  } catch {
    return false;
  }
}

function manualPower(value: unknown) {
  if (value === 'on' || value === 'off') return value;
  if (value == null) return null;
  return invalidResponse();
}

function nullableString(value: unknown): value is string | null {
  return value === null || typeof value === 'string';
}

export function parseResource(data: unknown): Resource {
  if (!isRecord(data) || !['id', 'resource_type', 'display_name', 'administrative_state'].every(
    key => typeof data[key] === 'string' && data[key] !== '',
  ) || !nullableString(data.description) || !isRecord(data.attributes)
      || !nullableString(data.created_at) || !nullableString(data.updated_at)
      || !nullableString(data.archived_at) || !Number.isSafeInteger(data.row_version)
      || (data.row_version as number) < 1) return invalidResponse();
  if ((data.notes !== undefined && !nullableString(data.notes))
      || (data.ssh_alias !== undefined && !nullableString(data.ssh_alias))
      || (data.link != null && (typeof data.link !== 'string' || !validResourceLink(data.link)))
      || (data.has_image !== undefined && typeof data.has_image !== 'boolean')) return invalidResponse();
  return { ...data, manual_power: manualPower(data.manual_power) } as unknown as Resource;
}

export interface ResourceQuery {
  name?: string;
  page: number;
  per_page: number;
  resource_type?: string;
  administrative_state?: string;
}

export async function getResources(query: ResourceQuery, signal?: AbortSignal): Promise<ResourcePage> {
  const params = new URLSearchParams({ page: String(query.page), per_page: String(query.per_page) });
  if (query.name) params.set('name', query.name);
  if (query.resource_type) params.set('resource_type', query.resource_type);
  if (query.administrative_state) params.set('administrative_state', query.administrative_state);
  const data = await request('/inventory/resources', { query: params, signal });
  if (!isRecord(data) || !Array.isArray(data.items) || !Number.isSafeInteger(data.total)
      || (data.total as number) < 0 || !Number.isSafeInteger(data.page) || (data.page as number) < 1
      || !Number.isSafeInteger(data.per_page) || (data.per_page as number) < 1
      || (data.per_page as number) > 100) return invalidResponse();
  return { items: data.items.map(parseResource), total: data.total as number,
    page: data.page as number, per_page: data.per_page as number };
}

export async function getResource(id: string, signal?: AbortSignal): Promise<Resource> {
  return parseResource(await request('/inventory/resources/' + encodeURIComponent(id), { signal }));
}

interface ResourceHost extends Resource {
  managed_by_proxmox: boolean;
}

export async function getResourceHosts(id: string, signal: AbortSignal): Promise<ResourceHost[]> {
  const data = await request(resourcePath(id) + '/hosts', { signal });
  if (!isRecord(data) || !Array.isArray(data.items)) return invalidResponse();
  return data.items.map(item => {
    if (!isRecord(item) || (item.managed_by_proxmox !== undefined && typeof item.managed_by_proxmox !== 'boolean')) {
      return invalidResponse();
    }
    return { ...parseResource(item), managed_by_proxmox: item.managed_by_proxmox === true };
  });
}

export async function getHostingOptions(id: string, signal: AbortSignal) {
  const data = await request('/inventory/resources/' + encodeURIComponent(id) + '/hosting', { signal });
  if (!isRecord(data) || !Array.isArray(data.current) || !Array.isArray(data.options)
      || typeof data.editable !== 'boolean') return invalidResponse();
  return { current: data.current.map(parseResource), options: data.options.map(parseResource), editable: data.editable };
}

export type ProxmoxMetrics =
  | { state: 'not_configured' | 'unavailable' }
  | { state: 'available'; power_state: 'running' | 'stopped' | 'paused'; node: string; vmid: number;
      cpu_percent: number; memory_bytes: number; memory_limit_bytes: number; observed_at: string };

export async function getProxmoxMetrics(id: string, signal?: AbortSignal): Promise<ProxmoxMetrics> {
  const data = await request('/inventory/resources/' + encodeURIComponent(id) + '/proxmox', { signal });
  if (!isRecord(data)) return invalidResponse();
  if (data.state === 'not_configured' || data.state === 'unavailable') return { state: data.state };
  if (data.state !== 'available' || !['running', 'stopped', 'paused'].includes(String(data.power_state))
      || typeof data.node !== 'string' || typeof data.vmid !== 'number' || !Number.isSafeInteger(data.vmid)
      || typeof data.cpu_percent !== 'number' || !Number.isFinite(data.cpu_percent) || data.cpu_percent < 0
      || typeof data.memory_bytes !== 'number' || !Number.isSafeInteger(data.memory_bytes) || data.memory_bytes < 0
      || typeof data.memory_limit_bytes !== 'number' || !Number.isSafeInteger(data.memory_limit_bytes) || data.memory_limit_bytes <= 0
      || typeof data.observed_at !== 'string' || !Number.isFinite(Date.parse(data.observed_at))) return invalidResponse();
  return data as ProxmoxMetrics;
}

export type ProxmoxKind = 'qemu' | 'lxc';

export interface ProxmoxCandidate {
  vmid: number;
  name: string;
  node: string;
  kind: ProxmoxKind;
  binding?: { mode: 'registered' | 'configured'; resource_id: string };
}

export type ProxmoxDecision =
  | { mode: 'create' }
  | { mode: 'associate' | 'reuse'; resource_id: string; replace_host_ids?: string[] };

type ProxmoxGuestApproval = Pick<ProxmoxCandidate, 'vmid' | 'name' | 'node' | 'kind'>
  & { decision: ProxmoxDecision };

export type ProxmoxApproval =
  | { vmid: number; state: 'approved'; resource_id: string; node_resource_id: string }
  | { vmid: number; state: 'review'; reason: string };

export interface ProxmoxTopology {
  cluster_id: string;
  nodes: string[];
  cluster_resource_id?: string;
  node_resource_ids?: Record<string, string>;
  network_resource_id?: string;
}

export type ProxmoxTopologyResult =
  | { state: 'approved'; resource_id: string }
  | { state: 'review'; reason: string; subject?: string; expected?: string;
      current_source?: string; current_target?: string; relation_type?: string; valid_from?: string };

export async function listProxmoxCandidates(signal?: AbortSignal): Promise<{
  items: ProxmoxCandidate[]; topology: ProxmoxTopology;
  visibility: { known_missing: number; templates_excluded: number };
}> {
  const data = await request('/inventory/proxmox/candidates', { signal });
  if (!isRecord(data) || !Array.isArray(data.items) || !isRecord(data.topology)
      || typeof data.topology.cluster_id !== 'string' || !Array.isArray(data.topology.nodes)
      || !data.topology.nodes.every(node => typeof node === 'string') || !isRecord(data.visibility)
      || !Number.isSafeInteger(data.visibility.known_missing) || Number(data.visibility.known_missing) < 0
      || !Number.isSafeInteger(data.visibility.templates_excluded) || Number(data.visibility.templates_excluded) < 0) {
    return invalidResponse();
  }
  const items = data.items.map((item): ProxmoxCandidate => {
    if (!isRecord(item) || !Number.isSafeInteger(item.vmid) || typeof item.name !== 'string'
        || typeof item.node !== 'string' || (item.kind !== 'qemu' && item.kind !== 'lxc')) return invalidResponse();
    const candidate: ProxmoxCandidate = { vmid: Number(item.vmid), name: item.name, node: item.node, kind: item.kind };
    if (item.binding !== undefined) {
      if (!isRecord(item.binding) || typeof item.binding.resource_id !== 'string'
          || (item.binding.mode !== 'configured' && item.binding.mode !== 'registered')) return invalidResponse();
      candidate.binding = { mode: item.binding.mode, resource_id: item.binding.resource_id };
    }
    return candidate;
  });
  return { items, topology: { cluster_id: data.topology.cluster_id, nodes: data.topology.nodes },
    visibility: { known_missing: Number(data.visibility.known_missing),
      templates_excluded: Number(data.visibility.templates_excluded) } };
}

function parseTopologyResult(value: unknown): ProxmoxTopologyResult {
  if (isRecord(value)) {
    if (value.state === 'approved' && typeof value.resource_id === 'string') {
      return { state: 'approved', resource_id: value.resource_id };
    }
    if (value.state === 'review' && typeof value.reason === 'string') {
      const result: ProxmoxTopologyResult = { state: 'review', reason: value.reason };
      for (const key of ['subject', 'expected', 'current_source', 'current_target', 'relation_type', 'valid_from'] as const) {
        if (typeof value[key] === 'string') result[key] = value[key];
      }
      return result;
    }
  }
  return invalidResponse();
}

export async function approveProxmoxCandidates(items: ProxmoxGuestApproval[], topology: ProxmoxTopology) {
  const data = await request('/inventory/proxmox/approvals', {
    method: 'POST', body: { items, topology }, csrf: await getCsrf(),
  });
  if (!isRecord(data) || !Array.isArray(data.items)) return invalidResponse();
  const approvals = data.items.map((item): ProxmoxApproval => {
    if (!isRecord(item) || !Number.isSafeInteger(item.vmid)) return invalidResponse();
    const vmid = Number(item.vmid);
    if (item.state === 'approved' && typeof item.resource_id === 'string' && typeof item.node_resource_id === 'string') {
      return { vmid, state: 'approved', resource_id: item.resource_id, node_resource_id: item.node_resource_id };
    }
    if (item.state === 'review' && typeof item.reason === 'string') return { vmid, state: 'review', reason: item.reason };
    return invalidResponse();
  });
  return { items: approvals, topology: parseTopologyResult(data.topology) };
}

export type MapResource = Pick<Resource, 'id' | 'display_name' | 'resource_type' | 'manual_power' | 'has_image' | 'link'>;
export type MapRelation = 'hosts' | 'member_of' | 'connected_to';
export interface MapEdge {
  parent_id: string;
  child_id: string;
  relation_type: MapRelation;
}
export interface InventoryMapData {
  resources: MapResource[];
  edges: MapEdge[];
}

export async function getInventoryMap(signal?: AbortSignal): Promise<InventoryMapData> {
  const data = await request('/inventory/map', { signal });
  if (!isRecord(data) || !Array.isArray(data.resources) || !Array.isArray(data.edges)) return invalidResponse();
  const resources: MapResource[] = data.resources.map(resource => {
    if (!isRecord(resource) || typeof resource.id !== 'string'
        || typeof resource.display_name !== 'string' || typeof resource.resource_type !== 'string'
        || (resource.has_image !== undefined && typeof resource.has_image !== 'boolean')) return invalidResponse();
    return { id: resource.id, display_name: resource.display_name, resource_type: resource.resource_type,
      manual_power: manualPower(resource.manual_power), has_image: resource.has_image === true,
      link: typeof resource.link === 'string' && validResourceLink(resource.link) ? resource.link : null };
  });
  const ids = new Set(resources.map(resource => resource.id));
  const edges: MapEdge[] = data.edges.map(edge => {
    if (!isRecord(edge) || typeof edge.parent_id !== 'string' || typeof edge.child_id !== 'string'
        || !ids.has(edge.parent_id) || !ids.has(edge.child_id)
        || (edge.relation_type !== 'hosts' && edge.relation_type !== 'member_of' && edge.relation_type !== 'connected_to')) {
      return invalidResponse();
    }
    return { parent_id: edge.parent_id, child_id: edge.child_id, relation_type: edge.relation_type };
  });
  return { resources, edges };
}

export interface NetworkLink { id: string; display_name: string; editable: boolean }

function networkLinks(data: unknown): NetworkLink[] {
  if (!isRecord(data) || !Array.isArray(data.items)) return invalidResponse();
  return data.items.map(item => {
    if (!isRecord(item) || typeof item.id !== 'string' || typeof item.display_name !== 'string' ||
      typeof item.editable !== 'boolean') return invalidResponse();
    return { id: item.id, display_name: item.display_name, editable: item.editable };
  });
}

function networksPath(resourceId: string) {
  return '/inventory/resources/' + encodeURIComponent(resourceId) + '/networks';
}

export async function getResourceNetworks(resourceId: string, signal: AbortSignal) {
  return networkLinks(await request(networksPath(resourceId), { signal }));
}

export async function saveResourceNetwork(resourceId: string, networkId: string, previousId?: string) {
  const body = { network_id: networkId, ...(previousId ? { replace_network_id: previousId } : {}) };
  return networkLinks(await request(networksPath(resourceId), { method: 'PUT', body, csrf: await getCsrf() }));
}
