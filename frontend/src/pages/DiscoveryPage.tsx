import { Icon } from '../components/Icon';
import { useCallback,useRef,useState } from 'react';
import { Link,useNavigate,useParams } from 'react-router';
import { useRemote } from '../api/useRemote';
import { ApiError,errorMessage } from '../api/client';
import { getDiscoveryConfig,wholeNetworkBudget,getJobs,startJob,cancelJob,getCandidate,createFromCandidate,associateCandidate } from '../api/discovery';
import { useSession } from '../auth/SessionProvider';
import { ErrorNotice,Loading } from '../components/Feedback';
import { formatDate } from '../components/ResourceState';
import { useDiscoveryJob,discoveryActive } from '../api/useDiscoveryJob';
import { DiscoveryEvidence } from '../components/DiscoveryEvidence';
import { ResourceState } from '../components/ResourceState';
import { ResourceForm } from './ResourceFormPage';

const statuses:Record<string,string>={queued:'Queued',running:'Running',cancelling:'Cancelling',cancelled:'Cancelled',completed:'Completed',interrupted:'Interrupted',failed:'Failed',timed_out:'Timed out'};
const operationalReasons:Record<string,string>={
  initializing:'Wait for the coordinator to start before running Discovery.',
  recovery_required:'An administrator must recover the service before another Discovery run.',
  journal_corrupt:'An administrator must review the run journal.',
  journal_unavailable:'The run journal is unavailable.',
  journal_in_use:'Another instance owns the run journal.',
  previous_instance_alive:'Shutdown of the previous instance is unconfirmed.',
  leadership_lost:'Leadership was lost. Contact the administrator.',
  leadership_unavailable:'This instance is not the active Discovery leader.',
  persistence_uncertain:'The result of a storage operation is uncertain. Contact the administrator.',
  shutting_down:'The service is shutting down.',
};

export function DiscoveryPage() {
  const { session,expire }=useSession();const navigate=useNavigate();
  const load=useCallback(async (signal:AbortSignal)=>{const config=await getDiscoveryConfig(signal);return {config,jobs:config.enabled?await getJobs(signal):[]};},[]);
  const {result,retry}=useRemote(load);
  const [network,setNetwork]=useState('');
  const [range,setRange]=useState(false);
  const [rejectedBudget,setRejectedBudget]=useState<string>();
  const [target,setTarget]=useState('');const [pending,setPending]=useState(false);const [error,setError]=useState<string|null>(null);const [uncertain,setUncertain]=useState(false);const busy=useRef(false);
  const policy=result.status==='success'?result.data.config.policy:null;
  const selected=policy?.networks.includes(network)?network:policy?.networks[0]??'';
  const ports=policy?.network_ports?.[selected]??policy?.ports??[];
  const ready=result.status==='success'&&result.data.config.operational.state==='READY';
  const budget=!range&&result.status==='success'?wholeNetworkBudget(result.data.config,selected):undefined;
  const budgetKey=budget&&policy?JSON.stringify([selected,budget.connection_seconds,policy.job_timeout]):undefined;
  const targetLimit=Boolean(budget&&policy&&budget.targets>policy.max_targets);
  const timeLimit=Boolean(budget&&policy&&
    (budget.connection_seconds>=policy.job_timeout||rejectedBudget===budgetKey));
  async function start(event:React.FormEvent) {
    event.preventDefault();if(busy.current||!ready||targetLimit||timeLimit)return;
    if(range&&!target.trim()){setError('Enter an IPv4 range in start-end format.');return;}
    busy.current=true;setPending(true);setError(null);
    try { const job=await startJob(selected,range?target.trim():selected);navigate('/discovery/jobs/'+job.id); }
    catch(failure) {
      if(failure instanceof ApiError&&failure.status===401)expire();
      else if(failure instanceof ApiError&&failure.code==='discovery_job_timeout_too_short'&&!range) {
        setRejectedBudget(budgetKey);
        setError(errorMessage(failure));
        retry();
      }
      else {setError(errorMessage(failure));setUncertain(!(failure instanceof ApiError)||failure.status===0||failure.status>=500);if(failure instanceof ApiError&&failure.status===503)retry();}
    } finally {busy.current=false;setPending(false);}
  }
  return <><div className="page-heading"><div><p className="eyebrow">NETWORK OBSERVATIONS</p><h1>Discovery</h1>
    <p className="muted">Review candidates before adding them to Inventory.</p></div></div>
    {result.status==='loading'&&<Loading/>}
    {result.status==='error'&&<ErrorNotice message={errorMessage(result.error)} retry={retry}/>}
    {result.status==='success'&&(!result.data.config.enabled?<ErrorNotice message="An administrator must authorize networks and prepare the database for Discovery."/>:<>
      <section className="surface detail-panel"><h2>Credential-free TCP Discovery</h2>
        <p role="status">{ready?'Discovery ready':result.data.config.operational.state==='STARTING'?'Discovery starting':'Discovery blocked'}</p>
        {!ready&&<ErrorNotice message={operationalReasons[result.data.config.operational.reason||'']||'Discovery readiness is unconfirmed. Contact the administrator. You can still view earlier runs.'}/>}
        {!session.user?.roles.includes('inventory_editor')&&<ul>{policy?.networks.map(net=><li key={net}>
          {net} · TCP {(policy.network_ports?.[net]??policy.ports).join(', ')}
        </li>)}</ul>}
        <p className="context-note">Maximum {result.data.config.policy!.max_targets} targets; {result.data.config.policy!.concurrency} concurrent connections; connection timeout {result.data.config.policy!.target_timeout}s; run time limit {result.data.config.policy!.job_timeout}s.</p>
        {session.user?.roles.includes('inventory_editor')&&<form onSubmit={start}>
          <label htmlFor="discovery-network">Authorized IPv4 network</label>
          <select id="discovery-network" value={selected} disabled={pending||!ready} onChange={event=>{setNetwork(event.target.value);setError(null);}}>
            {policy?.networks.map(net=><option key={net}>{net}</option>)}
          </select>
          <p>Authorized ports on this network: TCP {ports.join(', ')}.</p>
          <label htmlFor="discovery-scope">Run scope</label>
          <select id="discovery-scope" disabled={pending||!ready} value={range?'range':'whole'}
            onChange={event=>{setRange(event.target.value==='range');setError(null);}}>
            <option value="whole">Entire network</option><option value="range">IPv4 range</option>
          </select>
          {range&&<><label htmlFor="discovery-target">Start-end range</label>
            <input id="discovery-target" value={target} maxLength={80} onChange={event=>setTarget(event.target.value)}
              disabled={pending||!ready} placeholder="10.0.0.10 - 10.0.0.20"/></>}
          {budget&&<p className="context-note">
            {budget.targets} targets · up to {budget.connection_seconds} seconds for TCP connections alone.
            Allow extra time for coordination and recording results.
          </p>}
          {targetLimit&&<ErrorNotice message="The entire network exceeds the target limit per run."/>}
          {timeLimit&&<ErrorNotice message="The time limit is too short for the entire network. Adjust the limits or select a range."/>}
          {session.user?.roles.includes('security_admin')&&(targetLimit||timeLimit)&&<Link to="/admin"><Icon name="settings" /> Adjust limits in Administration</Link>}
          {error&&!timeLimit&&<ErrorNotice message={error}/>}
          <div className="page-actions"><button className="button" disabled={pending||uncertain||!ready||targetLimit||timeLimit}><Icon name="discovery" /> {pending?'Starting…':'Start Discovery'}</button>
            {uncertain&&<button type="button" className="button button-secondary" onClick={()=>{retry();setError('Review recent runs before starting again.');}}><Icon name="history" /> View runs</button>}</div>
        </form>}
      </section>
      <section className="surface detail-panel"><h2>Recent runs (up to 50)</h2>
        {!result.data.jobs.length?<p>No runs.</p>:<ul>{result.data.jobs.map(job=><li key={job.id}><Link to={'/discovery/jobs/'+job.id}><Icon name="details" /> {job.target}</Link> — {statuses[job.status] ?? 'Unknown status'} · {job.processed}/{job.total}</li>)}</ul>}
      </section>
    </>)}
    <p className="context-note">An intermediate device may answer TCP. Discovery records observations independently of device identity and inventory status.</p>
  </>;
}

export function DiscoveryJobPage() {
  const {jobId=''}=useParams();
  return <DiscoveryJobView key={jobId} jobId={jobId}/>;
}

function DiscoveryJobView({jobId}:{jobId:string}) {
  const {session,expire}=useSession();
  const {data,error:readError,refreshing,refresh}=useDiscoveryJob(jobId);
  const [pending,setPending]=useState(false);const [cancelRequested,setCancelRequested]=useState(false);
  const [error,setError]=useState<string|null>(null);const [filter,setFilter]=useState('detected');const busy=useRef(false);
  async function cancel(){
    if(busy.current||cancelRequested)return;
    busy.current=true;setPending(true);setError(null);
    try{await cancelJob(jobId);setCancelRequested(true);refresh();}
    catch(failure){if(failure instanceof ApiError&&failure.status===401)expire();else setError(errorMessage(failure));}
    finally{busy.current=false;setPending(false);}
  }
  const observations=data?.observations||[];
  const detected=observations.filter(o=>o.outcome==='responded').length;
  const noResponse=observations.filter(o=>o.outcome==='no_response').length;
  const failed=observations.filter(o=>o.outcome==='error').length;
  const visible=observations.filter(o=>filter==='all'||(filter==='detected'?o.outcome==='responded':
    o.outcome!=='responded'||o.evidence.ports.some(p=>p.result!=='connected')));
  return <><Link className="back-link" to="/discovery"><Icon name="back" /> Back to Discovery</Link><h1>Discovery run</h1>
    {error&&<ErrorNotice message={error}/>}
    {readError&&<ErrorNotice message={errorMessage(readError)} retry={refresh}/>}
    {!data&&!readError&&<Loading/>}
    {data&&<section className="surface detail-panel" aria-busy={refreshing}><h2>{data.target}</h2>
      <p role="status">{statuses[data.status] ?? 'Unknown status'} · {data.processed}/{data.total} targets processed</p>
      {data.policy&&<p className="context-note">
        Run time limit: {data.policy.job_timeout} s · Connection timeout: {data.policy.target_timeout} s ·
        {' '}Concurrency: {data.policy.concurrency} · TCP ports {data.policy.ports.join(', ')}
      </p>}
      <progress value={data.processed} max={data.total} aria-label="Discovery progress"/>
      <dl className="discovery-summary" aria-label="Discovery summary">
        <div><dt>Processed / total</dt><dd>{data.processed}/{data.total}</dd></div>
        <div><dt>Detected</dt><dd>{detected}</dd></div>
        <div><dt>No response</dt><dd>{noResponse}</dd></div>
        <div><dt>Detection failures</dt><dd>{failed}</dd></div>
      </dl>
      <div className="page-actions">
        {session.user?.roles.includes('inventory_editor')&&['queued','running'].includes(data.status)&&<button className="button button-secondary" disabled={pending||cancelRequested} onClick={()=>void cancel()}><Icon name="cancel" /> {cancelRequested?'Cancellation requested':'Cancel Discovery'}</button>}
        <button className="button button-secondary" onClick={refresh}><Icon name="refresh" /> Refresh results</button>
      </div>
      <p className="context-note">Cancelling stops new connections. Active connections finish within their timeout and their results are saved.</p>
      <label htmlFor="discovery-result-filter">Show results</label>
      <select id="discovery-result-filter" value={filter} onChange={event=>setFilter(event.target.value)}>
        <option value="detected">Detected candidates</option><option value="all">All results</option><option value="diagnostics">Diagnostics</option>
      </select>
      <p className="context-note">New results appear at the end. Diagnostics include refused connections, timeouts, and errors. Counts are by target.</p>
      <div className="table-scroll"><table className="discovery-results"><caption>Observations and candidates for this run</caption>
        <colgroup><col style={{width:160}}/><col style={{width:150}}/><col/><col style={{width:190}}/><col style={{width:170}}/></colgroup>
        <thead><tr><th>IP</th><th>Result</th><th>Evidence</th><th>Observed at</th><th>Decision</th></tr></thead>
        <tbody>{visible.map(o=><tr key={o.id}><td>{o.ip}</td><td>{o.outcome==='responded'?'Candidate':o.outcome==='error'?'Detection failure':'No response'}</td>
          <td><DiscoveryEvidence evidence={o.evidence}/></td><td>{formatDate(o.observed_at)}</td><td>
            {o.decision?<Link to={'/inventory/'+o.decision.resource_id}><Icon name="details" /> Linked resource</Link>:o.outcome==='responded'?<Link to={'/discovery/candidates/'+o.id}><Icon name="details" /> Review candidate</Link>:'No candidate'}</td></tr>)}</tbody></table></div>
      {!visible.length&&<p role="note">{discoveryActive(data.status)?'No results for this filter yet.':'No results match this filter.'}</p>}
      <p>A device may be online even if a port refuses the connection or gives no response. Review each candidate before adding it to Inventory.</p>
    </section>}
  </>;
}

export function DiscoveryCandidatePage() {
  const {candidateId=''}=useParams();const {session}=useSession();const navigate=useNavigate();
  const load=useCallback((signal:AbortSignal)=>getCandidate(candidateId,signal),[candidateId]);const {result,retry}=useRemote(load);
  const [creating,setCreating]=useState(false);const [distinct,setDistinct]=useState(false);const [resourceId,setResourceId]=useState('');const [pending,setPending]=useState(false);const [error,setError]=useState<string|null>(null);const busy=useRef(false);
  async function associate(id:string){if(busy.current||creating)return;busy.current=true;setPending(true);setError(null);try{const resource=await associateCandidate(candidateId,id);navigate('/inventory/'+resource.id);}catch(failure){setError(errorMessage(failure));retry();}finally{busy.current=false;setPending(false);}}
  if(result.status==='loading')return <Loading/>;
  if(result.status==='error')return <ErrorNotice message={errorMessage(result.error)} retry={retry}/>;
  const candidate=result.data;const canEdit=session.user?.roles.includes('inventory_editor');
  const needsReview=!!(candidate.possible_matches.length||candidate.previous_observations.length||candidate.matches_truncated);
  return <><Link className="back-link" to="/discovery"><Icon name="back" /> Back to Discovery</Link><h1>Review candidate</h1>
    <section className="surface detail-panel"><h2>Observation: {candidate.ip}</h2><p>Name unavailable. Type unknown.</p>
      <p><DiscoveryEvidence evidence={candidate.evidence}/> · {formatDate(candidate.observed_at)}</p>
      <p>Confirm the device identity using more than the IP address. Existing resources are preserved during review.</p>
      {candidate.decision?<p>Recorded decision: <Link to={'/inventory/'+candidate.decision.resource_id}><Icon name="details" /> View inventory resource</Link></p>:<>
        <h2>Potential matches</h2>
        {candidate.possible_matches.length?<ul>{candidate.possible_matches.map(m=><li key={m.id}><Link to={'/inventory/'+m.id}><Icon name="details" /> {m.display_name}</Link> <ResourceState value={m.administrative_state} />
          {canEdit&&<button className="button button-secondary button-small" disabled={pending||creating} onClick={()=>void associate(m.id)}><Icon name="link" /> Link to {m.display_name}</button>}</li>)}</ul>:<p>No known matches. Verify the device before creating a new resource.</p>}
        {candidate.matches_truncated&&<p>More matches exist. Review Inventory before making a decision.</p>}
        {!!candidate.previous_observations.length&&<><h2>Previous observations for this IP (up to 20)</h2><ul>{candidate.previous_observations.map(o=><li key={o.id}><Link to={'/discovery/jobs/'+o.job_id}><Icon name="details" /> {formatDate(o.observed_at)}</Link> — {o.outcome === 'responded' ? 'Responded' : o.outcome === 'no_response' ? 'No response' : 'Detection failure'}</li>)}</ul></>}
        {canEdit&&<><label htmlFor="associate-resource">UUID of another existing resource (manual link)</label>
          <input id="associate-resource" value={resourceId} onChange={event=>setResourceId(event.target.value)} disabled={pending||creating}/>
          <button className="button button-secondary" disabled={pending||creating||!resourceId.trim()} onClick={()=>void associate(resourceId.trim())}><Icon name="link" /> Link to this resource UUID</button>
          <p className="context-note">Linking keeps the resource and its existing administrative status.</p>
          {needsReview&&<label className="discovery-confirmation"><input type="checkbox" disabled={pending||creating} checked={distinct} onChange={event=>setDistinct(event.target.checked)}/><span>I reviewed the observations and matches and want to create a separate resource.</span></label>}</>}
      </>}
      {error&&<ErrorNotice message={error}/>}
    </section>
    {!candidate.decision&&canEdit&&(!needsReview||distinct)&&!pending&&<ResourceForm onPendingChange={setCreating} candidateSave={data=>createFromCandidate(candidateId,data,distinct)}/>}
  </>;
}
