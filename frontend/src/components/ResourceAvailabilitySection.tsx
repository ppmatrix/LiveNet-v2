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
import { AvailabilityIndicator, availabilityUnconfirmed, checkAvailability, noChecks } from './AvailabilityIndicator';

const defaults = { identifier_id:'',port:'22',interval_seconds:'60',timeout_ms:'3000' };

const cause:Record<string,string>={connected:'Ligação estabelecida',refused:'Ligação recusada',timeout:'Timeout',network_error:'Erro de rede',local_error:'Erro local',unclassified_error:'Erro não classificado'};
const condition:Record<string,string>={ready:'Pronto',disabled:'Desabilitado',
  blocked_target:'Bloqueado: associação IPv4 indisponível',
  blocked_resource:'Bloqueado: recurso inativo ou a aguardar reativação do check',
  blocked_controller:'Bloqueado: controlador sem prontidão confirmada'};
const waitingStatus = { label:'A aguardar primeira execução',tone:'neutral' as const };

function awaitingFirstResult(check:Check, service:CheckPage['service']) {
  return check.enabled && check.operational_condition==='ready' && !check.last_result &&
    check.freshness==='never_observed' && !service.network_paused && service.state!=='inactive';
}

function pollUntilFirstResult(data:CheckPage) {
  return data.items.some(check => awaitingFirstResult(check,data.service));
}

function operationalMessage(check:Check, service:CheckPage['service']) {
  if (check.operational_condition==='blocked_controller') {
    if (service.network_paused) return 'Bloqueado: operações de rede pausadas pelo controlador.';
    if (service.state==='inactive') return 'Bloqueado: o worker Monitoring está parado ou sem liderança.';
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
  const scopeMessage=restriction==='port'?'Esta porta TCP está fora do âmbito de Monitoring do controlador.'
    :restriction==='network'?'Este IPv4 está fora do âmbito de Monitoring do controlador.'
    :restriction==='namespace'?'O controlador não tem âmbito de Monitoring para este namespace.'
    :'Este IPv4 ou porta está fora do âmbito de Monitoring do controlador.';
  const locked=pending||uncertain||resourceRefreshing||archived||result.status!=='success';
  const canSave=!locked&&!!chosen&&validPort&&validTiming&&!!targetState&&targetState!=='outside_scope';
  const canActivate=canSave&&(targetState==='authorized'||targetState==='authorization_required')&&!data?.service.network_paused;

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

  async function mutate(action:'add'|'patch'|'enable'|'disable',check:Check|null=editing,activate=false){
    if(busy.current||locked)return;
    const writingDraft=action==='add'||action==='patch';
    if(writingDraft&&(!canSave||activate&&!canActivate))return;
    busy.current=true;setPending(true);setError(null);setNotice(null);
    const configuration={identifier_id:chosenId,namespace:chosen?.namespace,port,interval_seconds:interval,timeout_ms:timeout};
    try{
      if(action==='add'){
        const stored=await addCheck(resourceId,{...configuration,activate});
        setNotice(stored.enabled?'Check habilitado.':'Check guardado desabilitado.');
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
        'target_authorization_paused','check_already_configured'].includes(e.code);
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
      setError(null);setNotice('Estado atualizado. Consulte os checks antes de repetir.');
    }catch(e){setError(errorMessage(e));}finally{busy.current=false;setPending(false);}
  }
  return <section ref={section} id="disponibilidade" className="surface detail-panel attributes-panel" aria-labelledby="availability-title">
    <h2 id="availability-title">Disponibilidade</h2><p>TCP confirma apenas a disponibilidade da porta, sem comprovar a identidade do equipamento. Autorizar o destino ou guardar desabilitado não inicia checks.</p>
    {result.status==='loading'&&<Loading label="A carregar disponibilidade…"/>}
    {result.status==='error'&&<ErrorNotice message={errorMessage(result.error)} retry={retry}/>}
    {data&&<div role="status" aria-label="Serviço Monitoring">
      {data.service.state==='inactive'?<p>Serviço Monitoring globalmente inativo. Habilitar um check apenas guarda a configuração; não inicia o serviço.</p>
        :data.service.state==='leader_present'?<p>Liderança Monitoring observada. O estado de cada check indica a sua disponibilidade operacional.</p>
        :<p>Estado global do serviço Monitoring desconhecido.</p>}
      {data.service.network_paused&&<p>Operações de rede pausadas pelo controlador comum.</p>}
      {data.service.observed_at&&<p>Estado do serviço observado em {formatDate(data.service.observed_at)}.</p>}
      {result.status!=='success'&&<p>Última leitura disponível; o estado atual do serviço não foi confirmado.</p>}
      <button type="button" className="button button-secondary" disabled={pending||result.status==='loading'} onClick={retry}>Atualizar disponibilidade</button>
    </div>}
    {data&&<>{!data.items.length?<p><AvailabilityIndicator status={result.status === 'success' ? noChecks : availabilityUnconfirmed} /></p>:data.items.map(c=><article key={c.id} aria-label={'Check '+c.ipv4+':'+c.port}>
      <h3>{c.ipv4}:{c.port} · {c.namespace}</h3>
      <div aria-live="polite">
        <AvailabilityIndicator status={result.status==='success'&&awaitingFirstResult(c,data.service)
          ?waitingStatus:checkAvailability(c,result.status==='success')} />
        <p>Intervalo {c.interval_seconds} s · Timeout {c.timeout_ms} ms · {operationalMessage(c,data.service)}</p>
      </div>
      <p>Estado confirmado: {c.confirmed_state.toUpperCase()} · Estado efetivo: {c.operational_condition==='disabled'?'Desabilitado':c.operational_condition.startsWith('blocked_')?'Bloqueado':c.freshness==='stale'?'STALE':c.freshness==='clock_uncertain'?'UNKNOWN (relógio incerto)':c.confirmed_state.toUpperCase()}</p>
      <p>Freshness: {c.freshness} · Última verificação: {formatDate(typeof c.last_result?.completed_at==='string'?c.last_result.completed_at:null)} · Última observação válida: {formatDate(c.last_observation_at)} · Última causa: {cause[String(c.last_result?.technical_code)]??'Sem observação'}</p>
      <div className="page-actions">
        <button type="button" className="button button-secondary" onClick={()=>setHistory(c)}>Histórico {c.ipv4}:{c.port}</button>
        {editor&&!archived&&!c.enabled&&<button type="button" className="button button-secondary" disabled={locked} onClick={()=>edit(c)}>Editar {c.ipv4}:{c.port}</button>}
        {operator&&!archived&&<button type="button" className="button" disabled={locked} onClick={()=>void mutate(c.enabled?'disable':'enable',c)}>{c.enabled?'Desabilitar':'Habilitar'} {c.ipv4}:{c.port}</button>}
      </div>
    </article>)}<div className="pagination"><p>Página {data.page} · {data.total} checks</p><button type="button" disabled={pending||page<=1} onClick={()=>setPage(page-1)}>Checks anteriores</button><button type="button" disabled={pending||page*data.per_page>=data.total} onClick={()=>setPage(page+1)}>Checks seguintes</button></div></>}
    {notice&&<p role="status">{notice}</p>}
    {error&&<ErrorNotice message={error}/>}
    {uncertain&&<><p role="status">Consulte o estado atual antes de qualquer nova ação. Nenhuma escrita será repetida automaticamente.</p><button type="button" disabled={pending} onClick={()=>void review()}>Consultar disponibilidade atual</button></>}
    {editor&&!archived&&!denied&&!formOpen&&
      <button type="button" className="button" disabled={locked} onClick={()=>setFormOpen(true)}>Adicionar check TCP</button>}
    {operator&&!editor&&!archived&&!denied&&!formOpen&&
      <button type="button" className="button button-secondary" disabled={locked}
        onClick={()=>setFormOpen(true)}>Autorizar um destino TCP</button>}
    {formOpen&&!archived&&!denied&&<div role="group" aria-labelledby="check-form-title">
      <h3 id="check-form-title">{!editor?'Autorizar destino TCP':editing?'Editar check desabilitado':'Novo check TCP'}</h3>
      {addresses.result.status==='loading'&&<Loading label="A consultar os IPv4 ativos…"/>}
      {addresses.result.status==='error'&&<ErrorNotice message={errorMessage(addresses.result.error)} retry={addresses.retry}/>}
      {addresses.result.status==='success'&&!identifiers.length&&
        <ResourceIdentifiersSection resourceId={resourceId} archived={archived} resourceRefreshing={locked}
          inline onChanged={identifiersChanged} />}
      <label htmlFor="monitor-identifier">Associação IPv4</label>
      <select id="monitor-identifier" value={chosen?.id??''} disabled={locked||!identifiers.length}
        onChange={event=>setDraft({...draft,identifier_id:event.target.value})}>
        <option value="">Selecione um IPv4 ativo</option>
        {identifiers.map(i=><option key={i.id} value={i.id}>{i.normalized_value} · {i.namespace}</option>)}
      </select>
      <label htmlFor="monitor-port">Porta TCP</label>
      <input id="monitor-port" type="number" required min={1} max={65535}
        value={draft.port} disabled={locked} onChange={event=>setDraft({...draft,port:event.target.value})}/>
      {chosen&&validPort&&<div>
        <p>Destino TCP <strong>{chosen.normalized_value}:{port}</strong></p>
        {!targetState && target.result.status!=='error'&&<p role="status">A verificar o âmbito de Monitoring…</p>}
        {target.result.status==='error'&&<ErrorNotice message={errorMessage(target.result.error)} retry={target.retry}/>}
        {targetState==='outside_scope'&&<p>{scopeMessage}</p>}
        {targetState==='paused'&&<p>Operações de rede pausadas. É possível guardar desabilitado.</p>}
        {targetState==='unavailable'&&<p>A autorização pelo portal requer o perfil de Monitoring instalado.</p>}
        {targetState==='authorization_required'&&!operator&&<p>Para habilitar, peça a um operador de Monitoring que autorize o destino.</p>}
        {targetState==='authorized'&&<p role="status">Destino autorizado.</p>}
        {targetState==='authorization_required'&&operator&&(editing||!editor)&&
          <button type="button" className="button button-secondary" disabled={locked}
            onClick={()=>void authorize()}>Autorizar {chosen.normalized_value}:{port}</button>}
        {admin&&<Link className="resource-link" to={'/admin?namespace='+encodeURIComponent(chosen.namespace??'')+'#monitoring-scope'}>
          Âmbito de Monitoring por rede e portas
        </Link>}
      </div>}
      {editor&&<details>
        <summary>Opções avançadas</summary>
        <label htmlFor="monitor-interval_seconds">Intervalo (s)</label>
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
          onClick={()=>void mutate(editing?'patch':'add')}>{editing?'Guardar configuração':'Guardar desabilitado'}</button>}
        {editor&&operator&&!editing&&<button type="button" className="button" disabled={!canActivate}
          onClick={()=>void mutate('add',null,true)}>Adicionar e ativar</button>}
        <button type="button" className="button button-secondary" disabled={pending} onClick={closeForm}>Cancelar</button>
      </div>
    </div>}
    {history&&!denied&&<History key={history.id} resourceId={resourceId} check={history}/>}
  </section>;
}

function History({resourceId,check}:{resourceId:string;check:Check}){
  const [kind,setKind]=useState<'results'|'transitions'>('results');const [page,setPage]=useState(1);
  const load=useCallback((signal:AbortSignal)=>getHistory(resourceId,check.id,kind,page,signal),[resourceId,check.id,kind,page]);const {result,retry}=useRemote(load);
  return <section aria-label="Histórico de disponibilidade"><h3>Histórico {check.ipv4}:{check.port}</h3><p>Inclui configurações anteriores, identificadas pela revisão.</p>
    <button type="button" onClick={()=>{setKind('results');setPage(1);}}>Resultados técnicos</button><button type="button" onClick={()=>{setKind('transitions');setPage(1);}}>Transições</button>
    {result.status==='loading'&&<Loading/>}{result.status==='error'&&<ErrorNotice message={errorMessage(result.error)} retry={retry}/>}
    {result.status==='success'&&<><ul>{result.data.items.map(row=><li key={String(row.id)}>{formatDate(String(row.completed_at??row.occurred_at))} · Revisão {String(row.revision??'—')} · {String(row.ipv4??'')}:{String(row.port??'')} · {kind==='results'?(cause[String(row.technical_code)]??'Erro não classificado'):String(row.before_state).toUpperCase()+' → '+String(row.after_state).toUpperCase()}</li>)}</ul>
    {!result.data.items.length&&<p>Sem registos neste histórico.</p>}<p>Página {page} · {result.data.total} registos</p><button type="button" disabled={page<=1} onClick={()=>setPage(page-1)}>Histórico anterior</button><button type="button" disabled={page*result.data.per_page>=result.data.total} onClick={()=>setPage(page+1)}>Histórico seguinte</button></>}
  </section>;
}
