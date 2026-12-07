import { Icon } from './Icon';
import { useCallback,useEffect,useRef,useState } from 'react';
import { Link,useLocation } from 'react-router';
import { useSession } from '../auth/SessionProvider';
import { ApiError,errorMessage } from '../api/client';
import { useRemote } from '../api/useRemote';
import { getChecks,getCheck,getHistory,command,addCheck,getTargetAuthorization,authorizeTarget,MONITORING_REFRESH_MS } from '../api/monitoring';
import type { Check,CheckPage } from '../api/monitoring';
import { getIdentifiers } from '../api/identifiers';
import type { Identifier } from '../api/identifiers';
import { ResourceIdentifiersSection } from './ResourceIdentifiersSection';
import { ErrorNotice,Loading } from './Feedback';
import { formatDate } from './ResourceState';
import { AvailabilityIndicator, availabilityUnconfirmed, checkAvailability, freshnessLabels, noChecks } from './AvailabilityIndicator';

const defaults = { identifier_id:'',port:'22',interval_seconds:'60',timeout_ms:'3000' };

const cause:Record<string,string>={connected:'Connection established',refused:'Connection refused',timeout:'Timeout',network_error:'Network error',local_error:'Local error',unclassified_error:'Unclassified error'};
const condition:Record<string,string>={ready:'Ready',disabled:'Disabled',
  blocked_target:'Blocked · IPv4 association unavailable',
  blocked_resource:'Blocked · Resource inactive or check pending reactivation',
  blocked_controller:'Blocked · Controller readiness unconfirmed'};
const waitingStatus = { label:'Waiting for the first check',tone:'neutral' as const };

function awaitingFirstResult(check:Check, service:CheckPage['service']) {
  return check.enabled && check.operational_condition==='ready' && !check.last_result &&
    check.freshness==='never_observed' && !service.network_paused && service.state!=='inactive';
}

function pollUntilFirstResult(data:CheckPage) {
  return data.items.some(check => awaitingFirstResult(check,data.service));
}

function operationalMessage(check:Check, service:CheckPage['service']) {
  if (check.operational_condition==='blocked_controller') {
    if (service.network_paused) return 'Blocked · The controller has paused network operations.';
    if (service.state==='inactive') return 'Blocked · The Monitoring worker is stopped or has no leader.';
  }
  return condition[check.operational_condition];
}

export function ResourceAvailabilitySection(props:{
  resourceId:string;archived:boolean;resourceRefreshing?:boolean;
  identifiersRevision?:number;onIdentifiersChanged?:()=>void;
}){
  const {session}=useSession();const roles=session.user?.roles??[];
  if(!roles.includes('monitoring_reader')||!roles.some(r=>['inventory_reader','inventory_editor'].includes(r)))return null;
  return <Availability key={props.resourceId} {...props} editor={roles.includes('monitoring_editor')&&roles.includes('inventory_editor')} operator={roles.includes('monitoring_operator')&&roles.includes('inventory_editor')} admin={roles.includes('security_admin')}/>;
}

function Availability({resourceId,archived,resourceRefreshing=false,editor,operator,admin,identifiersRevision=0,onIdentifiersChanged}:{
  resourceId:string;archived:boolean;resourceRefreshing?:boolean;editor:boolean;operator:boolean;admin:boolean;
  identifiersRevision?:number;onIdentifiersChanged?:()=>void;
}){
  const { hash } = useLocation();
  const section = useRef<HTMLElement>(null);
  useEffect(() => {
    if (hash === '#disponibilidade') section.current?.scrollIntoView?.();
  }, [hash, resourceId]);
  const {expire}=useSession();const [page,setPage]=useState(1);const [snapshot,setSnapshot]=useState<CheckPage|null>(null);
  const load=useCallback(async(signal:AbortSignal)=>{const data=await getChecks(resourceId,page,signal);if(!signal.aborted)setSnapshot(data);return data;},[resourceId,page]);
  const {result,retry}=useRemote(load,MONITORING_REFRESH_MS,pollUntilFirstResult);
  const denied=result.status==='error'&&result.error instanceof ApiError&&[401,403,404].includes(result.error.status);
  const data=denied?null:result.status==='success'?result.data:snapshot;
  const [draft,setDraft]=useState(defaults);
  const [formOpen,setFormOpen]=useState(false);
  const [editing,setEditing]=useState<Check|null>(null);
  const [history,setHistory]=useState<Check|null>(null);
  const [error,setError]=useState<string|null>(null);
  const [notice,setNotice]=useState<string|null>(null);
  const [pending,setPending]=useState(false);
  const [uncertain,setUncertain]=useState(false);
  const busy=useRef(false);
  const loadAddresses=useCallback(async(signal:AbortSignal)=>{
    const rows:Identifier[]=[];
    if(!formOpen)return rows;
    let number=1;
    while(true){
      const response=await getIdentifiers(resourceId,'active',number,signal);
      rows.push(...response.items.filter(i=>i.state==='active'&&i.namespace&&
        i.network_admission!=='closing'&&i.network_admission!=='closed'));
      if(response.page*response.per_page>=response.total)return rows;
      number+=1;
    }
  },[resourceId,formOpen,identifiersRevision]);
  const addresses=useRemote(loadAddresses);
  const identifiers=addresses.result.status==='success'?addresses.result.data:[];
  const chosen=identifiers.find(i=>i.id===draft.identifier_id)
    ?? (!draft.identifier_id&&identifiers.length===1?identifiers[0]:undefined);
  const chosenId=chosen?.id;
  const port=Number(draft.port);
  const interval=Number(draft.interval_seconds);
  const timeout=Number(draft.timeout_ms);
  const validPort=Number.isInteger(port)&&port>=1&&port<=65535;
  const validTiming=Number.isInteger(interval)&&interval>=30&&interval<=2147483647&&
    Number.isInteger(timeout)&&timeout>=1&&timeout<=10000;
  const loadTarget=useCallback(async(signal:AbortSignal)=>formOpen&&chosenId&&validPort?
    {identifier:chosenId,port,authorization:await getTargetAuthorization(resourceId,chosenId,port,signal)}:null,
    [formOpen,chosenId,validPort,resourceId,port]);
  const target=useRemote(loadTarget);
  const observed=target.result.status==='success'?target.result.data:null;
  const currentTarget=observed&&observed.identifier===chosenId&&observed.port===port?observed.authorization:null;
  const targetState=currentTarget?.state;
  const restriction=currentTarget?.reason;
  const scopeMessage=restriction==='port'?'This TCP port is outside the controller’s Monitoring scope.'
    :restriction==='network'?'This IPv4 address is outside the controller’s Monitoring scope.'
    :restriction==='namespace'?'The controller has no Monitoring scope for this namespace.'
    :'This IP address or port is outside the controller’s Monitoring scope.';
  const locked=pending||uncertain||resourceRefreshing||archived||result.status!=='success';
  const validDraft = !locked && !!chosen && validPort && validTiming;
  const canSave = validDraft && !!targetState && targetState !== 'outside_scope' && targetState !== 'port_authorization_required';
  const canActivate=canSave&&(targetState==='authorized'||targetState==='authorization_required')&&!data?.service.network_paused;

  const canAuthorizePort = validDraft && admin && editor && operator &&
    targetState === 'port_authorization_required' && !data?.service.network_paused;

  function identifiersChanged(){
    addresses.retry();
    onIdentifiersChanged?.();
  }

  function closeForm(){
    setFormOpen(false);setEditing(null);setDraft(defaults);
  }

  function edit(c:Check){
    setEditing(c);setFormOpen(true);
    setDraft({identifier_id:c.identifier_id,port:String(c.port),interval_seconds:String(c.interval_seconds),timeout_ms:String(c.timeout_ms)});
  }

  async function mutate(action:'add'|'patch'|'enable'|'disable',check:Check|null=editing,activate=false,authorizePort=false){
    if(busy.current||locked)return;
    const writingDraft=action==='add'||action==='patch';
    if (writingDraft && (authorizePort ? !canAuthorizePort : !canSave || activate && !canActivate)) return;
    busy.current=true;setPending(true);setError(null);setNotice(null);
    const configuration={identifier_id:chosenId,namespace:chosen?.namespace,port,interval_seconds:interval,timeout_ms:timeout};
    try{
      if(action==='add'){
        const stored=await addCheck(resourceId,{...configuration,activate,...(authorizePort && {authorize_port:true})});
        setNotice(stored.enabled?'Check enabled.':'Check saved as disabled.');
        setPage(1);
      }else{
        await command(resourceId,action,action==='patch'?configuration:{},check??undefined);
      }
      if(writingDraft)closeForm();
      retry();setHistory(null);
    }catch(e){
      if(e instanceof ApiError&&e.status===401)expire();
      setError(errorMessage(e));
      const knownScopeError=e instanceof ApiError&&['target_not_allowed','target_outside_scope','target_authorization_required',
        'target_authorization_paused','check_already_configured','monitoring_scope_apply_unavailable',
        'monitoring_scope_apply_failed','monitoring_scope_firewall_failed','monitoring_scope_firewall_diverged'].includes(e.code);
      if(e instanceof ApiError&&e.code==='target_authorization_required'&&check&&action==='enable')edit(check);
      if(action==='add'){setPage(1);retry();}
      if(e instanceof ApiError&&e.code==='target_outside_scope')target.retry();
      setUncertain(!knownScopeError&&(!(e instanceof ApiError)||e.status===0||e.status>=500||e.status===409));
    }finally{busy.current=false;setPending(false);}
  }

  async function authorize(){
    if(!chosenId||busy.current||locked)return;
    busy.current=true;setPending(true);setError(null);
    try{await authorizeTarget(resourceId,chosenId,port);}
    catch(e){if(e instanceof ApiError&&e.status===401)expire();setError(errorMessage(e));}
    finally{target.retry();busy.current=false;setPending(false);}
  }

  async function review(){
    if(busy.current)return;busy.current=true;setPending(true);
    try{
      const fresh=await getChecks(resourceId,1);
      setPage(1);setSnapshot(fresh);
      if(editing)setEditing(await getCheck(resourceId,editing.id));
      setUncertain(false);retry();target.retry();
      setError(null);setNotice('Status refreshed. Review the checks before trying again.');
    }catch(e){setError(errorMessage(e));}finally{busy.current=false;setPending(false);}
  }
  return <section ref={section} id="disponibilidade" className="surface detail-panel attributes-panel" aria-labelledby="availability-title">
    <h2 id="availability-title">Availability</h2><p>TCP checks confirm port availability only. Checks run after you enable them.</p>
    {result.status==='loading'&&<Loading label="Loading availability…"/>}
    {result.status==='error'&&<ErrorNotice message={errorMessage(result.error)} retry={retry}/>}
    {data&&<div role="status" aria-label="Monitoring service">
      {data.service.state==='inactive'?<p>The Monitoring service is inactive. Enabling a check saves its configuration. Start the service to run the check.</p>
        :data.service.state==='leader_present'?<p>Monitoring has an active leader. Each check shows its current status.</p>
        :<p>Overall Monitoring status is unknown.</p>}
      {data.service.network_paused&&<p>The shared controller has paused network operations.</p>}
      {data.service.observed_at&&<p>Service status observed at {formatDate(data.service.observed_at)}.</p>}
      {result.status!=='success'&&<p>Showing the last reading. Current service status is unconfirmed.</p>}
      <button type="button" className="button button-secondary" disabled={pending||result.status==='loading'} onClick={retry}><Icon name="refresh" /> Refresh availability</button>
    </div>}
    {data&&<>{!data.items.length?<p><AvailabilityIndicator status={result.status === 'success' ? noChecks : availabilityUnconfirmed} /></p>:data.items.map(c=><article key={c.id} aria-label={'Check '+c.ipv4+':'+c.port}>
      <h3>{c.ipv4}:{c.port} · {c.namespace}</h3>
      <div aria-live="polite">
        <AvailabilityIndicator status={result.status==='success'&&awaitingFirstResult(c,data.service)
          ?waitingStatus:checkAvailability(c,result.status==='success')} />
        <p>Interval {c.interval_seconds} s · Timeout {c.timeout_ms} ms · {operationalMessage(c,data.service)}</p>
      </div>
      <p>Confirmed status: {c.confirmed_state.toUpperCase()} · Effective status: {c.operational_condition==='disabled'?'Disabled':c.operational_condition.startsWith('blocked_')?'Blocked':c.freshness==='stale'?'STALE':c.freshness==='clock_uncertain'?'Unknown (clock unconfirmed)':c.confirmed_state.toUpperCase()}</p>
      <p>Freshness: {freshnessLabels[c.freshness]} · Last check: {formatDate(typeof c.last_result?.completed_at==='string'?c.last_result.completed_at:null)} · Last valid observation: {formatDate(c.last_observation_at)} · Last result reason: {cause[String(c.last_result?.technical_code)]??'No observation'}</p>
      <div className="page-actions">
        <button type="button" className="button button-secondary" onClick={()=>setHistory(c)}><Icon name="history" /> History {c.ipv4}:{c.port}</button>
        {editor&&!archived&&!c.enabled&&<button type="button" className="button button-secondary" disabled={locked} onClick={()=>edit(c)}><Icon name="edit" /> Edit {c.ipv4}:{c.port}</button>}
        {operator&&!archived&&<button type="button" className="button" disabled={locked} onClick={()=>void mutate(c.enabled?'disable':'enable',c)}><Icon name={c.enabled ? 'stop' : 'play'} /> {c.enabled?'Disable':'Enable'} {c.ipv4}:{c.port}</button>}
      </div>
    </article>)}<div className="pagination"><p>Page {data.page} · {data.total} checks</p><button type="button" disabled={pending||page<=1} onClick={()=>setPage(page-1)}><Icon name="previous" /> Previous checks</button><button type="button" disabled={pending||page*data.per_page>=data.total} onClick={()=>setPage(page+1)}><Icon name="next" /> Next checks</button></div></>}
    {notice&&<p role="status">{notice}</p>}
    {error&&<ErrorNotice message={error}/>}
    {uncertain&&<><p role="status">Review the current status before trying again.</p><button type="button" disabled={pending} onClick={()=>void review()}><Icon name="refresh" /> Check current availability</button></>}
    {editor&&!archived&&!denied&&!formOpen&&
      <button type="button" className="button" disabled={locked} onClick={()=>setFormOpen(true)}><Icon name="add" /> Add TCP check</button>}
    {operator&&!editor&&!archived&&!denied&&!formOpen&&
      <button type="button" className="button button-secondary" disabled={locked}
        onClick={()=>setFormOpen(true)}><Icon name="authorize" /> Authorize a TCP target</button>}
    {formOpen&&!archived&&!denied&&<div role="group" aria-labelledby="check-form-title">
      <h3 id="check-form-title">{!editor?'Authorize TCP target':editing?'Edit disabled check':'New TCP check'}</h3>
      {addresses.result.status==='loading'&&<Loading label="Loading active IPv4 addresses…"/>}
      {addresses.result.status==='error'&&<ErrorNotice message={errorMessage(addresses.result.error)} retry={addresses.retry}/>}
      {addresses.result.status==='success'&&!identifiers.length&&
        <ResourceIdentifiersSection resourceId={resourceId} archived={archived} resourceRefreshing={locked}
          inline onChanged={identifiersChanged} />}
      <label htmlFor="monitor-identifier">IPv4 association</label>
      <select id="monitor-identifier" value={chosen?.id??''} disabled={locked||!identifiers.length}
        onChange={event=>setDraft({...draft,identifier_id:event.target.value})}>
        <option value="">Select an active IPv4 address</option>
        {identifiers.map(i=><option key={i.id} value={i.id}>{i.normalized_value} · {i.namespace}</option>)}
      </select>
      <label htmlFor="monitor-port">TCP port</label>
      <input id="monitor-port" type="number" required min={1} max={65535}
        value={draft.port} disabled={locked} onChange={event=>setDraft({...draft,port:event.target.value})}/>
      {chosen&&validPort&&<div>
        <p>TCP target <strong>{chosen.normalized_value}:{port}</strong></p>
        {!targetState && target.result.status!=='error'&&<p role="status">Checking Monitoring scope…</p>}
        {target.result.status==='error'&&<ErrorNotice message={errorMessage(target.result.error)} retry={target.retry}/>}
        {targetState==='outside_scope'&&<p>{scopeMessage}</p>}
        {targetState==='port_authorization_required' &&
          <p>Authorize TCP {port} for {chosen.normalized_value} before enabling this check.</p>}
        {targetState==='paused'&&<p>Network operations are paused. You can save the check as disabled.</p>}
        {targetState==='unavailable'&&<p>Install the Monitoring profile to authorize targets through the portal.</p>}
        {targetState==='authorization_required'&&!operator&&<p>Ask a Monitoring operator to authorize the target before enabling the check.</p>}
        {targetState==='authorized'&&<p role="status">Target authorized.</p>}
        {targetState==='authorization_required'&&operator&&(editing||!editor)&&
          <button type="button" className="button button-secondary" disabled={locked}
            onClick={()=>void authorize()}><Icon name="authorize" /> Authorize {chosen.normalized_value}:{port}</button>}
        {admin&&<Link className="resource-link" to={'/admin?namespace='+encodeURIComponent(chosen.namespace??'')+'#monitoring-scope'}>
          <Icon name="settings" /> Monitoring scope by network and port
        </Link>}
      </div>}
      {editor&&<details>
        <summary>Advanced options</summary>
        <label htmlFor="monitor-interval_seconds">Interval (s)</label>
        <input id="monitor-interval_seconds" type="number" min={30} max={2147483647}
          value={draft.interval_seconds} disabled={locked}
          onChange={event=>setDraft({...draft,interval_seconds:event.target.value})}/>
        <label htmlFor="monitor-timeout_ms">Timeout (ms)</label>
        <input id="monitor-timeout_ms" type="number" min={1} max={10000}
          value={draft.timeout_ms} disabled={locked}
          onChange={event=>setDraft({...draft,timeout_ms:event.target.value})}/>
      </details>}
      <div className="page-actions">
        {editor&&<button type="button" className="button button-secondary" disabled={!canSave}
          onClick={()=>void mutate(editing?'patch':'add')}><Icon name="save" /> {editing?'Save configuration':'Save as disabled'}</button>}
        {editor && operator && !editing && (targetState === 'port_authorization_required'
          ? <button type="button" className="button" disabled={!canAuthorizePort}
              onClick={() => void mutate('add', null, true, true)}><Icon name="authorize" /> Authorize and enable</button>
          : <button type="button" className="button" disabled={!canActivate}
              onClick={() => void mutate('add', null, true)}><Icon name="add" /> Add and enable</button>)}
        <button type="button" className="button button-secondary" disabled={pending} onClick={closeForm}><Icon name="cancel" /> Cancel</button>
      </div>
    </div>}
    {history&&!denied&&<History key={history.id} resourceId={resourceId} check={history}/>}
  </section>;
}

function History({resourceId,check}:{resourceId:string;check:Check}){
  const [kind,setKind]=useState<'results'|'transitions'>('results');const [page,setPage]=useState(1);
  const load=useCallback((signal:AbortSignal)=>getHistory(resourceId,check.id,kind,page,signal),[resourceId,check.id,kind,page]);const {result,retry}=useRemote(load);
  return <section aria-label="Availability history"><h3>History {check.ipv4}:{check.port}</h3><p>Previous configurations are listed by revision.</p>
    <button type="button" onClick={()=>{setKind('results');setPage(1);}}><Icon name="list" /> Technical results</button><button type="button" onClick={()=>{setKind('transitions');setPage(1);}}><Icon name="monitoring" /> Transitions</button>
    {result.status==='loading'&&<Loading/>}{result.status==='error'&&<ErrorNotice message={errorMessage(result.error)} retry={retry}/>}
    {result.status==='success'&&<><ul>{result.data.items.map(row=><li key={String(row.id)}>{formatDate(String(row.completed_at??row.occurred_at))} · Revision {String(row.revision??'—')} · {String(row.ipv4??'')}:{String(row.port??'')} · {kind==='results'?(cause[String(row.technical_code)]??'Unclassified error'):String(row.before_state).toUpperCase()+' → '+String(row.after_state).toUpperCase()}</li>)}</ul>
    {!result.data.items.length&&<p>No history entries.</p>}<p>Page {page} · {result.data.total} entries</p><button type="button" disabled={page<=1} onClick={()=>setPage(page-1)}><Icon name="previous" /> Previous history entries</button><button type="button" disabled={page*result.data.per_page>=result.data.total} onClick={()=>setPage(page+1)}><Icon name="next" /> Next history entries</button></>}
  </section>;
}
