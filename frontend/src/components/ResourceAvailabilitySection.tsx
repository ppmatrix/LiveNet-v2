import { useCallback,useEffect,useRef,useState } from 'react';
import { useLocation } from 'react-router';
import { useSession } from '../auth/SessionProvider';
import { ApiError,errorMessage } from '../api/client';
import { useRemote } from '../api/useRemote';
import { getChecks,getCheck,getHistory,command,getTargetAuthorization,authorizeTarget } from '../api/monitoring';
import type { Check,CheckPage } from '../api/monitoring';
import { getIdentifiers } from '../api/identifiers';
import type { Identifier } from '../api/identifiers';
import { ErrorNotice,Loading } from './Feedback';
import { formatDate } from './ResourceState';
import { AvailabilityIndicator, availabilityUnconfirmed, checkAvailability, noChecks } from './AvailabilityIndicator';

const cause:Record<string,string>={connected:'Ligação estabelecida',refused:'Ligação recusada',timeout:'Timeout',network_error:'Erro de rede',local_error:'Erro local',unclassified_error:'Erro não classificado'};
const condition:Record<string,string>={ready:'Pronto',disabled:'Desabilitado',blocked_target:'Bloqueado: associação IPv4',blocked_resource:'Bloqueado: recurso; requer disable/enable',blocked_controller:'Bloqueado: controlador'};

export function ResourceAvailabilitySection(props:{resourceId:string;archived:boolean;resourceRefreshing?:boolean}){
  const {session}=useSession();const roles=session.user?.roles??[];
  if(!roles.includes('monitoring_reader')||!roles.some(r=>['inventory_reader','inventory_editor'].includes(r)))return null;
  return <Availability key={props.resourceId} {...props} editor={roles.includes('monitoring_editor')&&roles.includes('inventory_editor')} operator={roles.includes('monitoring_operator')&&roles.includes('inventory_editor')}/>;
}

function Availability({resourceId,archived,resourceRefreshing=false,editor,operator}:{resourceId:string;archived:boolean;resourceRefreshing?:boolean;editor:boolean;operator:boolean}){
  const { hash } = useLocation();
  const section = useRef<HTMLElement>(null);
  useEffect(() => {
    if (hash === '#disponibilidade') section.current?.scrollIntoView?.();
  }, [hash, resourceId]);
  const {expire}=useSession();const [page,setPage]=useState(1);const [snapshot,setSnapshot]=useState<CheckPage|null>(null);
  const load=useCallback(async(signal:AbortSignal)=>{const data=await getChecks(resourceId,page,signal);if(!signal.aborted)setSnapshot(data);return data;},[resourceId,page]);
  const {result,retry}=useRemote(load);
  const denied=result.status==='error'&&result.error instanceof ApiError&&[401,403,404].includes(result.error.status);
  const data=denied?null:result.status==='success'?result.data:snapshot;
  const [draft,setDraft]=useState({identifier_id:'',namespace:'',port:'22',interval_seconds:'60',timeout_ms:'3000'});
  const [operatorDraft,setOperatorDraft]=useState(false);
  const [chosen,setChosen]=useState<{id:string;ipv4:string;namespace:string}|null>(null);
  const [editing,setEditing]=useState<Check|null>(null);const [history,setHistory]=useState<Check|null>(null);
  const [identifiers,setIdentifiers]=useState<Identifier[]>([]);const [idPage,setIdPage]=useState(1);const [idMore,setIdMore]=useState(false);
  const [error,setError]=useState<string|null>(null);const [pending,setPending]=useState(false);const [uncertain,setUncertain]=useState(false);const busy=useRef(false);
  const locked=pending||uncertain||resourceRefreshing||archived||result.status!=='success';
  async function ids(n=1){try{const d=await getIdentifiers(resourceId,'active',n);setIdentifiers(d.items.filter(i=>i.namespace));setIdPage(n);setIdMore(d.page*d.per_page<d.total);}catch(e){setError(errorMessage(e));}}
  async function mutate(action:'create'|'patch'|'enable'|'disable',check:Check|null=editing){
    if(busy.current||locked)return;busy.current=true;setPending(true);setError(null);
    try{
      const body=['enable','disable'].includes(action)?{}:{...draft,port:Number(draft.port),interval_seconds:Number(draft.interval_seconds),timeout_ms:Number(draft.timeout_ms)};
      await command(resourceId,action,body,check??undefined);
      if(action==='create'||action==='patch'){setEditing(null);setChosen(null);setDraft({identifier_id:'',namespace:'',port:'22',interval_seconds:'60',timeout_ms:'3000'});}
      retry();setHistory(null);
    }catch(e){if(e instanceof ApiError&&e.status===401)expire();setError(errorMessage(e));setUncertain(!(e instanceof ApiError)||e.status===0||e.status>=500||
      (e.status===409&&!['target_not_allowed','target_outside_scope','target_authorization_required'].includes(e.code)));}
    finally{busy.current=false;setPending(false);}
  }
  async function review(){
    if(busy.current)return;busy.current=true;setPending(true);
    try{const fresh=await getChecks(resourceId,page);setSnapshot(fresh);if(editing)setEditing(await getCheck(resourceId,editing.id));setUncertain(false);retry();setError('Leitura atualizada. Reveja os checks antes de uma nova ação.');}
    catch(e){setError(errorMessage(e));}finally{busy.current=false;setPending(false);}
  }
  function edit(c:Check){setEditing(c);setChosen({id:c.identifier_id,ipv4:c.ipv4,namespace:c.namespace});setDraft({identifier_id:c.identifier_id,namespace:c.namespace,port:String(c.port),interval_seconds:String(c.interval_seconds),timeout_ms:String(c.timeout_ms)});void ids();}
  return <section ref={section} id="disponibilidade" className="surface detail-panel attributes-panel" aria-labelledby="availability-title">
    <h2 id="availability-title">Disponibilidade</h2><p>TCP confirma apenas a disponibilidade da porta, sem comprovar a identidade do equipamento. Criar ou editar não habilita o check.</p>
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
      <AvailabilityIndicator status={checkAvailability(c, result.status === 'success')} />
      <p>Intervalo {c.interval_seconds} s · Timeout {c.timeout_ms} ms · {condition[c.operational_condition]}</p>
      <p>Estado confirmado: {c.confirmed_state.toUpperCase()} · Estado efetivo: {c.operational_condition==='disabled'?'Desabilitado':c.operational_condition.startsWith('blocked_')?'Bloqueado':c.freshness==='stale'?'STALE':c.freshness==='clock_uncertain'?'UNKNOWN (relógio incerto)':c.confirmed_state.toUpperCase()}</p>
      <p>Freshness: {c.freshness} · Última verificação: {formatDate(typeof c.last_result?.completed_at==='string'?c.last_result.completed_at:null)} · Última observação válida: {formatDate(c.last_observation_at)} · Última causa: {cause[String(c.last_result?.technical_code)]??'Sem observação'}</p>
      <div className="page-actions">
        <button type="button" className="button button-secondary" onClick={()=>setHistory(c)}>Histórico {c.ipv4}:{c.port}</button>
        {editor&&!archived&&!c.enabled&&<button type="button" className="button button-secondary" disabled={locked} onClick={()=>edit(c)}>Editar {c.ipv4}:{c.port}</button>}
        {operator&&!archived&&<button type="button" className="button" disabled={locked} onClick={()=>void mutate(c.enabled?'disable':'enable',c)}>{c.enabled?'Desabilitar':'Habilitar'} {c.ipv4}:{c.port}</button>}
      </div>
    </article>)}<div className="pagination"><p>Página {data.page} · {data.total} checks</p><button type="button" disabled={pending||page<=1} onClick={()=>setPage(page-1)}>Checks anteriores</button><button type="button" disabled={pending||page*data.per_page>=data.total} onClick={()=>setPage(page+1)}>Checks seguintes</button></div></>}
    {error&&<ErrorNotice message={error}/>}
    {uncertain&&<><p role="status">Consulte o estado atual antes de qualquer nova ação. Nenhuma escrita será repetida automaticamente.</p><button type="button" disabled={pending} onClick={()=>void review()}>Consultar disponibilidade atual</button></>}
    {operator&&!editor&&!archived&&!denied&&!operatorDraft&&
      <button type="button" className="button button-secondary" disabled={locked}
        onClick={()=>{setOperatorDraft(true);void ids();}}>Autorizar um destino TCP</button>}
    {(editor||operator&&operatorDraft)&&!archived&&!denied&&<form
      onSubmit={e=>{e.preventDefault();if(editor)void mutate(editing?'patch':'create');}}>
      <h3>{!editor?'Autorizar destino TCP':editing?'Editar check desabilitado':'Novo check desabilitado'}</h3>
      <button type="button" className="button button-secondary" disabled={pending} onClick={()=>void ids()}>Consultar associações IPv4</button>
      <label htmlFor="monitor-identifier">Associação IPv4</label><select id="monitor-identifier" value={draft.identifier_id} disabled={locked} onChange={e=>{const id=identifiers.find(i=>i.id===e.target.value);if(id){setChosen({id:id.id,ipv4:id.normalized_value,namespace:id.namespace??''});setDraft({...draft,identifier_id:id.id,namespace:id.namespace??''});}}}>
        <option value="">Selecione uma associação contextualizada</option>
        {chosen&&!identifiers.some(i=>i.id===chosen.id)&&<option value={chosen.id}>{chosen.ipv4} · {chosen.namespace}</option>}
        {identifiers.map(i=><option key={i.id} value={i.id}>{i.normalized_value} · {i.namespace}</option>)}
      </select><p>Namespace: {draft.namespace||'Não selecionado'}</p>
      {(idMore||idPage>1)&&<div><button type="button" disabled={pending||idPage<=1} onClick={()=>void ids(idPage-1)}>Associações anteriores</button><button type="button" disabled={pending||!idMore} onClick={()=>void ids(idPage+1)}>Associações seguintes</button></div>}
      {(['port','interval_seconds','timeout_ms'] as const).slice(0,editor?3:1).map((name,i)=><div key={name}><label htmlFor={'monitor-'+name}>{['Porta TCP','Intervalo (s)','Timeout (ms)'][i]}</label><input id={'monitor-'+name} type="number" required min={name==='interval_seconds'?30:1} max={name==='port'?65535:name==='timeout_ms'?10000:2147483647} value={draft[name]} disabled={locked} onChange={e=>setDraft({...draft,[name]:e.target.value})}/></div>)}
      {chosen && Number.isInteger(Number(draft.port)) && Number(draft.port) >= 1 && Number(draft.port) <= 65535 &&
        <TargetAuthorization key={chosen.id + ':' + draft.port} resourceId={resourceId}
          identifier={chosen.id} ipv4={chosen.ipv4} port={Number(draft.port)} operator={operator} locked={locked} />}
      {editor&&<button className="button" disabled={locked||!draft.identifier_id}>{editing?'Guardar configuração':'Criar check desabilitado'}</button>}
      {editing&&<button type="button" disabled={pending} onClick={()=>setEditing(null)}>Cancelar edição do check</button>}
    </form>}
    {history&&!denied&&<History key={history.id} resourceId={resourceId} check={history}/>}
  </section>;
}

function TargetAuthorization({ resourceId, identifier, ipv4, port, operator, locked }: {
  resourceId: string; identifier: string; ipv4: string; port: number; operator: boolean; locked: boolean;
}) {
  const { expire } = useSession();
  const load = useCallback((signal: AbortSignal) =>
    getTargetAuthorization(resourceId, identifier, port, signal), [resourceId, identifier, port]);
  const { result, retry } = useRemote(load);
  const [pending, setPending] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const [failure, setFailure] = useState<string>();
  const endpoint = ipv4 + ':' + port;
  const state = confirmed ? 'authorized' : result.status === 'success' ? result.data : null;

  async function authorize() {
    setPending(true);
    setFailure(undefined);
    try {
      setConfirmed(await authorizeTarget(resourceId, identifier, port) === 'authorized');
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) expire();
      else setFailure(errorMessage(e));
      retry();
    } finally {
      setPending(false);
    }
  }

  return <div>
    <p>Destino TCP <strong>{endpoint}</strong></p>
    {result.status === 'loading' && <p role="status">A verificar a autorização…</p>}
    {result.status === 'error' && <p>Não foi possível confirmar a autorização de {endpoint}.</p>}
    {state === 'unavailable' && <p>A autorização pelo portal ainda não está disponível nesta instalação.</p>}
    {state === 'paused' && <p>As operações de rede estão pausadas. Aguarde a reposição do controlador.</p>}
    {state === 'outside_scope' && <p>{endpoint} está fora do âmbito de rede de Monitoring. Confirme a associação e a porta ou contacte o administrador.</p>}
    {state === 'authorization_required' && <>
      <p>{operator ? 'Autorize o destino antes de guardar o check.' : 'Peça a um operador de Monitoring que autorize este destino.'}</p>
      {operator && <button type="button" className="button button-secondary" disabled={locked || pending}
        onClick={() => void authorize()}>Autorizar {endpoint}</button>}
    </>}
    {state === 'authorized' && <p role="status">Destino autorizado. Guarde o check desabilitado antes de o habilitar.</p>}
    {failure && <ErrorNotice message={failure} />}
  </div>;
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
