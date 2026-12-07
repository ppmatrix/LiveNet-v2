import { Icon } from './Icon';
import { useCallback,useState } from 'react';
import { Link } from 'react-router';
import { getResourceDiscoveryHistory } from '../api/discovery';
import { useRemote } from '../api/useRemote';
import { ApiError,errorMessage } from '../api/client';
import { DiscoveryEvidence } from './DiscoveryEvidence';
import { ErrorNotice,Loading } from './Feedback';
import { formatDate } from './ResourceState';

export function ResourceDiscoverySection({resourceId}:{resourceId:string}) {
  const [page,setPage]=useState(1);
  const load=useCallback((signal:AbortSignal)=>getResourceDiscoveryHistory(resourceId,page,signal),[resourceId,page]);
  const {result,retry}=useRemote(load);
  const data=result.status==='success'?result.data:null;
  return <section className="surface detail-panel attributes-panel" aria-labelledby="resource-discovery-title">
    <h2 id="resource-discovery-title">Discovery</h2>
    <p>The IP address below records a past observation only.</p>
    {result.status==='loading'&&<Loading label="Loading Discovery history…"/>}
    {result.status==='error'&&<ErrorNotice message={'Could not load Discovery history. '+errorMessage(result.error)}
      retry={result.error instanceof ApiError&&[403,404].includes(result.error.status)?undefined:retry}/>}
    {data&&(data.total===0?<p>No Discovery observations are linked to this resource.</p>:<>
      <p>Observations added or linked manually, newest first.</p>
      <div className="table-scroll"><table><caption>Resource Discovery history</caption>
        <thead><tr><th scope="col">Observed IP</th><th scope="col">Observed at</th><th scope="col">TCP evidence</th><th scope="col">Decision</th><th scope="col">Original run</th></tr></thead>
        <tbody>{data.items.map(item=><tr key={item.id}>
          <td className="identifier">{item.ip}</td><td><time dateTime={item.observed_at}>{formatDate(item.observed_at)}</time></td>
          <td><DiscoveryEvidence evidence={item.evidence}/></td>
          <td>{item.decision.mode==='create'?'Added':'Linked'}<p className="context-note">Decision time <time dateTime={item.decision.decided_at}>{formatDate(item.decision.decided_at)}</time></p></td>
          <td><Link to={'/discovery/jobs/'+encodeURIComponent(item.job_id)}><Icon name="details" /> View run</Link></td>
        </tr>)}</tbody>
      </table></div>
      <div className="pagination"><p>Page {data.page} · {data.total} linked observations</p><div>
        <button className="button button-secondary button-small" disabled={data.page<=1} onClick={()=>setPage(data.page-1)}><Icon name="previous" /> Previous observations</button>
        <button className="button button-secondary button-small" disabled={data.page*data.per_page>=data.total} onClick={()=>setPage(data.page+1)}><Icon name="next" /> Next observations</button>
      </div></div>
    </>)}
  </section>;
}
