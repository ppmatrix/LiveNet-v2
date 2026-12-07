import { invalidResponse,isRecord,request } from './client';
import { getCsrf } from './auth';

export const MONITORING_REFRESH_MS = 15_000;
export interface Check {
  id:string;resource_id:string;identifier_id:string;namespace:string;ipv4:string;port:number;
  interval_seconds:number;timeout_ms:number;row_version:number;revision:number;enabled:boolean;
  operational_condition:'ready'|'disabled'|'blocked_target'|'blocked_resource'|'blocked_controller';
  confirmed_state:'unknown'|'up'|'down';freshness:'never_observed'|'fresh'|'stale'|'clock_uncertain';
  last_observation_at:string|null;last_result:Record<string,unknown>|null;effective_state?:EffectiveState;
}
export interface Page<T>{items:T[];total:number;page:number;per_page:number}
export interface MonitoringService {
  state:'inactive'|'leader_present'|'unknown';network_paused:boolean|null;observed_at:string|null;
}
export interface CheckPage extends Page<Check>{service:MonitoringService}
type EffectiveState = 'unknown'|'up'|'down'|'stale'|'disabled'|'blocked';
export interface OverviewCheck extends Check {
  resource_name:string;
  check_type:'tcp';
  effective_state:EffectiveState;
  authorized:boolean|null;
}
export interface OverviewEvent {
  id:string;
  resource_id:string;
  resource_name:string;
  ipv4:string;
  port:number;
  occurred_at:string;
  after_state:'up'|'down';
}
export interface Overview extends Page<OverviewCheck> {
  service:MonitoringService;
  summary:Record<'total'|'enabled'|'disabled'|'connected'|'failed'|'no_results',number>;
  events:OverviewEvent[];
}
export const problemLabels = {
  outage: 'Unavailable',
  stale: 'No recent observation',
  no_results: 'No results yet',
  no_evidence: 'No valid observations',
  clock_uncertain: 'Observation time unconfirmed',
};
type ProblemKind = keyof typeof problemLabels;
interface MonitoringProblem {
  check_id:string;
  resource_id:string;
  resource_name:string;
  ipv4:string;
  port:number;
  last_observation_at:string|null;
  kind:ProblemKind;
}
export interface AlertFilters { resource_id:string; kind:string; from:string; to:string }
interface Alerts extends Omit<Page<OverviewEvent>, 'items'> {
  service:MonitoringService;
  resources:{id:string;display_name:string}[];
  problems:MonitoringProblem[];
  events:OverviewEvent[];
}
const root=(rid:string)=>'/inventory/resources/'+encodeURIComponent(rid)+'/monitoring/checks';
function check(d:unknown,rid:string):Check {
  if(!isRecord(d)||d.resource_id!==rid||!['id','identifier_id','namespace','ipv4'].every(k=>typeof d[k]==='string'&&d[k])
    ||!['port','interval_seconds','timeout_ms','row_version','revision'].every(k=>Number.isSafeInteger(d[k])&&Number(d[k])>0)
    ||typeof d.enabled!=='boolean'||!['ready','disabled','blocked_target','blocked_resource','blocked_controller'].includes(String(d.operational_condition))
    ||!['unknown','up','down'].includes(String(d.confirmed_state))||!['never_observed','fresh','stale','clock_uncertain'].includes(String(d.freshness))
    ||(d.effective_state!==undefined&&!['unknown','up','down','stale','disabled','blocked'].includes(String(d.effective_state)))
    ||!(d.last_observation_at===null||typeof d.last_observation_at==='string')||!(d.last_result===null||isRecord(d.last_result)))return invalidResponse();
  return d as unknown as Check;
}
function page<T>(d:unknown,decode:(v:unknown)=>T):Page<T>{
  if(!isRecord(d)||!Array.isArray(d.items)||!Number.isSafeInteger(d.total)||Number(d.total)<0||!Number.isSafeInteger(d.page)||Number(d.page)<1||!Number.isSafeInteger(d.per_page)||Number(d.per_page)<1||Number(d.per_page)>100)return invalidResponse();
  return {items:d.items.map(decode),total:Number(d.total),page:Number(d.page),per_page:Number(d.per_page)};
}
export async function getChecks(rid:string,n=1,signal?:AbortSignal):Promise<CheckPage>{
  const raw=await request(root(rid),{signal,query:new URLSearchParams({page:String(n),per_page:'20'})});
  const checks=page(raw,v=>check(v,rid));
  // Older APIs cannot prove service activity; never infer it from enabled checks.
  const service=isRecord(raw)&&raw.service!==undefined ? serviceStatus(raw.service)
    : {state:'unknown' as const,network_paused:null,observed_at:null};
  return {...checks,service};
}
export function serviceStatus(s:unknown):MonitoringService {
  if(!isRecord(s)||!['inactive','leader_present'].includes(String(s.state))||typeof s.network_paused!=='boolean'||typeof s.observed_at!=='string'||!Number.isFinite(Date.parse(s.observed_at)))return invalidResponse();
  return s as unknown as MonitoringService;
}

export type ResourceAvailability = 'up' | 'down' | 'unknown';

export async function getResourceAvailability(signal: AbortSignal, resourceId?: string): Promise<Map<string, ResourceAvailability>> {
  const query = resourceId ? new URLSearchParams({resource_id:resourceId}) : undefined;
  const raw = await request('/monitoring/resource-availability', { signal, query });
  if (!isRecord(raw) || !Array.isArray(raw.items)) return invalidResponse();
  const states = new Map<string, ResourceAvailability>();
  for (const item of raw.items) {
    if (!isRecord(item) || typeof item.resource_id !== 'string' || states.has(item.resource_id)
        || (item.state !== 'up' && item.state !== 'down' && item.state !== 'unknown')) return invalidResponse();
    states.set(item.resource_id, item.state);
  }
  return states;
}

export async function getOverview(n:number, signal:AbortSignal):Promise<Overview> {
  const raw=await request('/monitoring/overview',{signal,query:new URLSearchParams({page:String(n),per_page:'20'})});
  if(!isRecord(raw)||!isRecord(raw.summary)||!Array.isArray(raw.events)) return invalidResponse();
  const summary=raw.summary;
  if(!['total','enabled','disabled','connected','failed','no_results'].every(k=>Number.isSafeInteger(summary[k])&&Number(summary[k])>=0))return invalidResponse();
  const checks=page<OverviewCheck>(raw,d=>{
    if(!isRecord(d)||typeof d.resource_id!=='string'||typeof d.resource_name!=='string'||d.check_type!=='tcp'
      ||!['unknown','up','down','stale','disabled','blocked'].includes(String(d.effective_state))
      ||!(d.authorized===null||typeof d.authorized==='boolean'))return invalidResponse();
    return {...check(d,d.resource_id),resource_name:d.resource_name,check_type:d.check_type,
      effective_state:d.effective_state as EffectiveState,authorized:d.authorized};
  });
  const events=raw.events.map(event);
  return {...checks,service:serviceStatus(raw.service),summary:summary as Overview['summary'],events};
}

function event(d:unknown):OverviewEvent {
  if(!isRecord(d)||!['id','resource_id','resource_name','ipv4','occurred_at'].every(k=>typeof d[k]==='string')
    ||!Number.isInteger(d.port)||(d.after_state!=='up'&&d.after_state!=='down'))return invalidResponse();
  return d as unknown as OverviewEvent;
}

export async function getAlerts(n:number, filters:AlertFilters, signal:AbortSignal):Promise<Alerts> {
  const query=new URLSearchParams({page:String(n),per_page:'20'});
  if(filters.resource_id)query.set('resource_id',filters.resource_id);
  if(filters.kind)query.set('kind',filters.kind);
  if(filters.from)query.set('from',filters.from+'T00:00:00Z');
  if(filters.to){
    const end=new Date(filters.to+'T00:00:00Z');
    end.setUTCDate(end.getUTCDate()+1);
    query.set('to',end.toISOString());
  }
  const raw=await request('/monitoring/alerts',{signal,query});
  if(!isRecord(raw)||!Array.isArray(raw.problems)||!Array.isArray(raw.resources))return invalidResponse();
  const {items:events,...paging}=page({...raw,items:raw.events},event);
  const problems=raw.problems.map((d:unknown):MonitoringProblem=>{
    if(!isRecord(d)||!['check_id','resource_id','resource_name','ipv4'].every(k=>typeof d[k]==='string')
      ||!Number.isInteger(d.port)||typeof d.kind!=='string'||!Object.hasOwn(problemLabels,d.kind)
      ||!(d.last_observation_at===null||typeof d.last_observation_at==='string'))return invalidResponse();
    return d as unknown as MonitoringProblem;
  });
  const resources=raw.resources.map((d:unknown)=>{
    if(!isRecord(d)||typeof d.id!=='string'||typeof d.display_name!=='string')return invalidResponse();
    return {id:d.id,display_name:d.display_name};
  });
  return {...paging,events,problems,resources,service:serviceStatus(raw.service)};
}
export async function getCheck(rid:string,id:string){return check(await request(root(rid)+'/'+encodeURIComponent(id)),rid);}
export async function getHistory(rid:string,id:string,kind:'results'|'transitions',n=1,signal?:AbortSignal){
  return page(await request(root(rid)+'/'+encodeURIComponent(id)+'/'+kind,{signal,query:new URLSearchParams({page:String(n),per_page:'20'})}),v=>{
    if(!isRecord(v)||v.check_id!==id||typeof v.id!=='string'||(kind==='results'?typeof v.technical_code!=='string':typeof v.after_state!=='string'))return invalidResponse();return v;
  });
}
const authorizationStates = ['authorized', 'authorization_required', 'port_authorization_required', 'outside_scope', 'paused', 'unavailable'] as const;
type AuthorizationState = typeof authorizationStates[number];

type ScopeRestriction = 'network' | 'port' | 'namespace';
function authorization(data: unknown, port: number): { state:AuthorizationState; reason?:ScopeRestriction } {
  if (!isRecord(data) || data.port !== port || !authorizationStates.includes(data.state as AuthorizationState))
    return invalidResponse();
  const reason = data.reason;
  return { state:data.state as AuthorizationState,
    reason:reason==='network'||reason==='port'||reason==='namespace'?reason:undefined };
}

export async function getTargetAuthorization(rid: string, identifier: string, port: number, signal: AbortSignal) {
  const query = new URLSearchParams({ identifier_id: identifier, port: String(port) });
  return authorization(await request(root(rid) + '/target-authorization', { query, signal }), port);
}

export async function authorizeTarget(rid: string, identifier: string, port: number) {
  return authorization(await request(root(rid) + '/target-authorization', {
    method: 'POST', body: { identifier_id: identifier, port }, csrf: await getCsrf(),
  }), port);
}

export async function addCheck(rid:string, body:unknown):Promise<Check> {
  const idempotencyKey=crypto.randomUUID();
  return check(await request(root(rid)+'/add',{
    method:'POST', body, csrf:await getCsrf(), idempotencyKey,
  }),rid);
}

export async function command(rid:string,action:'create'|'patch'|'enable'|'disable',body:unknown,check?:Check){
  const idempotencyKey=crypto.randomUUID();
  const path=root(rid)+(check?'/'+encodeURIComponent(check.id):'')+(['enable','disable'].includes(action)?'/'+action:'');
  const d=await request(path,{method:action==='patch'?'PATCH':'POST',body,csrf:await getCsrf(),idempotencyKey,
    ifMatch:check?'"mon-check:'+check.id+':'+check.row_version+'"':undefined});
  if(!isRecord(d)||typeof d.id!=='string'||!Number.isSafeInteger(d.row_version)||Number(d.row_version)<1||typeof d.enabled!=='boolean')return invalidResponse();
  return d;
}
