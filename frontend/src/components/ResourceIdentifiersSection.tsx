import { Icon } from './Icon';
import { useCallback,useId,useRef,useState } from 'react';
import { Link } from 'react-router';
import { useSession } from '../auth/SessionProvider';
import { useRemote } from '../api/useRemote';
import { ApiError,errorMessage } from '../api/client';
import { addIdentifier,closeIdentifier,getIdentifiers,coincidences } from '../api/identifiers';
import type { Coincidences,Identifier } from '../api/identifiers';
import { ErrorNotice,Loading } from './Feedback';
import { formatDate } from './ResourceState';

export function ResourceIdentifiersSection({resourceId,archived,resourceRefreshing=false,onChanged,revision=0,inline=false}:{
  resourceId:string;archived:boolean;resourceRefreshing?:boolean;onChanged:()=>void;revision?:number;inline?:boolean;
}) {
  const formId=useId();
  const {session,expire}=useSession();const [state,setState]=useState('active');const [page,setPage]=useState(1);
  const load=useCallback((signal:AbortSignal)=>getIdentifiers(resourceId,state,page,signal),[resourceId,state,page,revision]);
  const {result,retry}=useRemote(load);const data=result.status==='success'?result.data:null;
  const [value,setValue]=useState('');const [namespace,setNamespace]=useState('');const [conflict,setConflict]=useState<Coincidences|null>(null);
  const [closing,setClosing]=useState<Identifier|null>(null);const [error,setError]=useState<string|null>(null);
  const [pending,setPending]=useState(false);const [uncertain,setUncertain]=useState(false);const busy=useRef(false);
  const editor=session.user?.roles.includes('inventory_editor')&&!archived;
  async function mutate(close=false,confirm:Coincidences|null=null) {
    if(busy.current||!data||uncertain||resourceRefreshing)return;busy.current=true;setPending(true);setError(null);
    try {
      if(close&&closing)await closeIdentifier(resourceId,closing.id,data.resource_row_version);
      else await addIdentifier(resourceId,value,namespace,data.resource_row_version,confirm);
      setValue('');setConflict(null);setClosing(null);retry();onChanged();
    } catch(failure) {
      if(failure instanceof ApiError&&failure.status===401)expire();
      setError(errorMessage(failure));setConflict(coincidences(failure));
      const unknown=!(failure instanceof ApiError)||failure.status===0||failure.status>=500;
      setUncertain(unknown);
      if(failure instanceof ApiError&&['version_conflict','conflict_changed'].includes(failure.code)) {setConflict(null);retry();}
    } finally {busy.current=false;setPending(false);}
  }
  function view(next:string){setState(next);setPage(1);}
  async function review() {
    if(busy.current)return;busy.current=true;setPending(true);
    try {
      await getIdentifiers(resourceId,'all',1);
      setUncertain(false);setClosing(null);setConflict(null);setError('Data refreshed. Review the associations before trying again.');
      view('active');retry();onChanged();
    } catch(failure){setError(errorMessage(failure));}
    finally{busy.current=false;setPending(false);}
  }
  return <section className={inline?undefined:'surface detail-panel attributes-panel'} aria-labelledby={formId+'-title'}>
    {inline?<h4 id={formId+'-title'}>Register IPv4 for the check</h4>:<h2 id={formId+'-title'}>Identifiers</h2>}
    <p>Manually registered IPv4 addresses are recorded without contacting the device.</p>
    {!inline&&<div className="page-actions"><button type="button" className="button button-secondary" onClick={()=>view('active')} disabled={pending}><Icon name="list" /> Active IPv4 addresses</button>
      <button type="button" className="button button-secondary" onClick={()=>view('closed')} disabled={pending}><Icon name="history" /> Identifier history</button></div>}
    {result.status==='loading'&&<Loading label="Loading identifiers…"/>}
    {result.status==='error'&&<ErrorNotice message={errorMessage(result.error)} retry={retry}/>}
    {!inline&&data&&<>{!data.items.length?<p>{state==='active'?'No active IPv4 addresses.':'No closed associations.'}</p>:<div className="table-scroll"><table><caption>{state==='active'?'Active IPv4 addresses':'Closed associations'}</caption>
      <thead><tr><th>IPv4</th><th>Namespace</th><th>Source</th><th>Validity</th><th>Action</th></tr></thead>
      <tbody>{data.items.map(item=><tr key={item.id}><td>{item.normalized_value}{item.identifier_value!==item.normalized_value&&<p>Original: {item.identifier_value}</p>}</td>
        <td>{item.namespace??'No context recorded'}</td><td>{item.source_type==='manual'?'Manual registration':item.source_type}</td>
        <td>{formatDate(item.valid_from)} — {item.valid_until?formatDate(item.valid_until):'Open'}{item.network_admission==='closing'&&<p>Closure pending · New admissions are blocked.</p>}</td>
        <td>{editor&&item.source_type==='manual'&&item.state==='active'&&<button type="button" className="button button-secondary" disabled={pending||uncertain||resourceRefreshing} onClick={()=>setClosing(item)}><Icon name="cancel" /> {item.network_admission==='closing'?'Finish closing':'Close'} {item.normalized_value}</button>}</td></tr>)}</tbody>
    </table></div>}
    <div className="pagination"><p>Page {data.page} · {data.total} identifiers</p><div>
      <button type="button" className="button button-secondary" disabled={pending||data.page<=1} onClick={()=>setPage(page-1)}><Icon name="previous" /> Previous identifiers</button>
      <button type="button" className="button button-secondary" disabled={pending||data.page*data.per_page>=data.total} onClick={()=>setPage(page+1)}><Icon name="next" /> Next identifiers</button></div></div></>}
    {error&&<ErrorNotice message={error}/>}
    {uncertain&&<p role="status">The result is uncertain. Review the identifiers before trying again.</p>}
    {uncertain&&<button type="button" className="button button-secondary" disabled={pending} onClick={()=>void review()}><Icon name="refresh" /> Check current identifiers</button>}
    {editor&&<form onSubmit={e=>{e.preventDefault();void mutate();}}>
      <label htmlFor={formId+'-ipv4'}>IPv4 address</label><input id={formId+'-ipv4'} value={value} maxLength={64} disabled={pending||uncertain||resourceRefreshing} onChange={e=>{setValue(e.target.value);setConflict(null);}}/>
      <label htmlFor={formId+'-namespace'}>Logical namespace</label><input id={formId+'-namespace'} value={namespace} maxLength={255} disabled={pending||uncertain||resourceRefreshing} onChange={e=>{setNamespace(e.target.value);setConflict(null);}}/>
      <button className="button" disabled={!data||pending||uncertain||resourceRefreshing||!value||!namespace}><Icon name="add" /> {inline?'Register IPv4':'Add IPv4'}</button>
    </form>}
    {conflict&&editor&&<div role="group" aria-label="Review matches"><p>Matching associations exist. You can confirm that they coexist.</p>
      <p>{conflict.visible_total} authorized matches, {conflict.conflicts.length} shown.</p>
      {conflict.truncated&&<p role="status">Only the first 20 authorized matches are shown. Confirmation covers all matching associations.</p>}
      <ul>{conflict.conflicts.map(c=><li key={c.identifier_id}><Link to={'/inventory/'+encodeURIComponent(c.resource_id)}><Icon name="details" /> View matching resource</Link></li>)}</ul>
      <button type="button" className="button" disabled={pending||uncertain||resourceRefreshing||!data} onClick={()=>void mutate(false,conflict)}><Icon name="confirm" /> I confirm these associations can coexist in this namespace</button></div>}
    {closing&&editor&&<div role="group" aria-label="Confirm closure"><p>Close {closing.normalized_value} in {closing.namespace}? The association will remain in the history.</p>
      <button type="button" className="button" disabled={pending||uncertain||resourceRefreshing||!data} onClick={()=>void mutate(true)}><Icon name="confirm" /> Confirm closure</button>
      <button type="button" className="button button-secondary" disabled={pending} onClick={()=>setClosing(null)}><Icon name="cancel" /> Cancel closure</button></div>}
  </section>;
}
