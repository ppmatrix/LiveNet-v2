import { invalidResponse, isRecord, request } from './client';
import { serviceStatus } from './monitoring';
import type { MonitoringService } from './monitoring';

interface Target { check_id:string; namespace:string; ipv4:string; port:number }
interface Check {
  id:string; resource_id:string; resource_name:string; ipv4:string; port:number;
  enabled:boolean; interval_seconds:number; timeout_ms:number;
}

interface Checks { items:Check[]; total:number; page:number; per_page:number }

interface Operations {
  environment:string|null;
  version:string|null;
  https:'reachable'|'unknown';
  discovery:{state:'STARTING'|'READY'|'BLOCKED'|'UNKNOWN';mode:'controlled'|'legacy'|'blocked'|null};
  monitoring:MonitoringService|null;
  checks:Checks|null;
  monitoring_targets:Target[]|null;
}

export async function getOperations(page:number, signal:AbortSignal):Promise<Operations> {
  const raw=await request('/admin/operations',{signal,query:new URLSearchParams({page:String(page)})});
  if(!isRecord(raw)||!(raw.environment===null||typeof raw.environment==='string')
    ||!(raw.version===null||typeof raw.version==='string')
    ||(raw.https!=='reachable'&&raw.https!=='unknown')
    ||!isRecord(raw.discovery)||!['STARTING','READY','BLOCKED','UNKNOWN'].includes(String(raw.discovery.state))
    ||!(raw.discovery.mode===null||['controlled','legacy','blocked'].includes(String(raw.discovery.mode)))
    ||!(raw.monitoring_targets===null||Array.isArray(raw.monitoring_targets)))return invalidResponse();
  const monitoring=raw.monitoring===null?null:serviceStatus(raw.monitoring);
  const targets=raw.monitoring_targets?.map((row:unknown):Target=>{
    if(!isRecord(row)||typeof row.check_id!=='string'||typeof row.namespace!=='string'
       ||typeof row.ipv4!=='string'||!Number.isInteger(row.port))return invalidResponse();
    return row as unknown as Target;
  })??null;
  const checks = raw.checks;
  if (checks !== null && (!isRecord(checks) || !Array.isArray(checks.items) ||
      !['total','page','per_page'].every(key => Number.isSafeInteger(checks[key])) ||
      checks.items.some(row => !isRecord(row) || typeof row.enabled !== 'boolean' ||
        !['id','resource_id','resource_name','ipv4'].every(key => typeof row[key] === 'string') ||
        !['port','interval_seconds','timeout_ms'].every(key => Number.isSafeInteger(row[key]))))) return invalidResponse();
  return {checks:checks as Checks|null,environment:raw.environment,version:raw.version,https:raw.https,
    discovery:raw.discovery as Operations['discovery'],monitoring,monitoring_targets:targets};
}

export async function getMonitoringScope(namespace: string | null, signal: AbortSignal) {
  const query = namespace ? new URLSearchParams({ namespace }) : undefined;
  const data = await request('/admin/monitoring-scope', { query, signal });
  if (!isRecord(data) || !(data.namespace === null || typeof data.namespace === 'string') ||
      typeof data.paused !== 'boolean') return invalidResponse();
  const scoped = data.network_ports;
  const binding = data.binding;
  const validPorts = (value:unknown):value is number[] => Array.isArray(value) &&
    value.every(p => Number.isInteger(p) && p >= 1 && p <= 65535);
  let rows: {network:string;ports:number[]}[] = [];
  if (scoped !== undefined) {
    if (!isRecord(scoped) || !Object.values(scoped).every(validPorts)) return invalidResponse();
    rows = Object.entries(scoped).map(([network,ports]) => ({network,ports:ports as number[]}));
  } else if (binding !== null) {
    if (!isRecord(binding) || !Array.isArray(binding.networks) ||
        !binding.networks.every(n => typeof n === 'string') || !validPorts(binding.ports))
      return invalidResponse();
    const ports = binding.ports;
    rows = binding.networks.map(network => ({network,ports}));
  }
  return { namespace:data.namespace, rows, paused:data.paused };
}
