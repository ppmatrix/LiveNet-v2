import { invalidResponse,isRecord,request } from './client';
import { getCsrf } from './auth';
export interface Check {
  id:string;resource_id:string;identifier_id:string;namespace:string;ipv4:string;port:number;
  interval_seconds:number;timeout_ms:number;row_version:number;revision:number;enabled:boolean;
  operational_condition:'ready'|'disabled'|'blocked_target'|'blocked_resource'|'blocked_controller';
  confirmed_state:'unknown'|'up'|'down';freshness:'never_observed'|'fresh'|'stale'|'clock_uncertain';
  last_observation_at:string|null;last_result:Record<string,unknown>|null;
}
export interface Page<T>{items:T[];total:number;page:number;per_page:number}
const root=(rid:string)=>'/inventory/resources/'+encodeURIComponent(rid)+'/monitoring/checks';
function check(d:unknown,rid:string):Check {
  if(!isRecord(d)||d.resource_id!==rid||!['id','identifier_id','namespace','ipv4'].every(k=>typeof d[k]==='string'&&d[k])
    ||!['port','interval_seconds','timeout_ms','row_version','revision'].every(k=>Number.isSafeInteger(d[k])&&Number(d[k])>0)
    ||typeof d.enabled!=='boolean'||!['ready','disabled','blocked_target','blocked_resource','blocked_controller'].includes(String(d.operational_condition))
    ||!['unknown','up','down'].includes(String(d.confirmed_state))||!['never_observed','fresh','stale','clock_uncertain'].includes(String(d.freshness))
    ||!(d.last_observation_at===null||typeof d.last_observation_at==='string')||!(d.last_result===null||isRecord(d.last_result)))return invalidResponse();
  return d as unknown as Check;
}
function page<T>(d:unknown,decode:(v:unknown)=>T):Page<T>{
  if(!isRecord(d)||!Array.isArray(d.items)||!Number.isSafeInteger(d.total)||Number(d.total)<0||!Number.isSafeInteger(d.page)||Number(d.page)<1||!Number.isSafeInteger(d.per_page)||Number(d.per_page)<1||Number(d.per_page)>100)return invalidResponse();
  return {items:d.items.map(decode),total:Number(d.total),page:Number(d.page),per_page:Number(d.per_page)};
}
export async function getChecks(rid:string,n=1,signal?:AbortSignal){return page(await request(root(rid),{signal,query:new URLSearchParams({page:String(n),per_page:'20'})}),v=>check(v,rid));}
export async function getCheck(rid:string,id:string){return check(await request(root(rid)+'/'+encodeURIComponent(id)),rid);}
export async function getHistory(rid:string,id:string,kind:'results'|'transitions',n=1,signal?:AbortSignal){
  return page(await request(root(rid)+'/'+encodeURIComponent(id)+'/'+kind,{signal,query:new URLSearchParams({page:String(n),per_page:'20'})}),v=>{
    if(!isRecord(v)||v.check_id!==id||typeof v.id!=='string'||(kind==='results'?typeof v.technical_code!=='string':typeof v.after_state!=='string'))return invalidResponse();return v;
  });
}
export async function command(rid:string,action:'create'|'patch'|'enable'|'disable',body:unknown,check?:Check){
  const idempotencyKey=crypto.randomUUID();
  const path=root(rid)+(check?'/'+encodeURIComponent(check.id):'')+(['enable','disable'].includes(action)?'/'+action:'');
  const d=await request(path,{method:action==='patch'?'PATCH':'POST',body,csrf:await getCsrf(),idempotencyKey,
    ifMatch:check?'"mon-check:'+check.id+':'+check.row_version+'"':undefined});
  if(!isRecord(d)||typeof d.id!=='string'||!Number.isSafeInteger(d.row_version)||Number(d.row_version)<1||typeof d.enabled!=='boolean')return invalidResponse();
  return d;
}
