import { ResourceKind } from '../components/ResourceKind';
import { useCallback, useState } from 'react';
import { Link, useParams } from 'react-router';
import { ApiError, errorMessage, invalidResponse } from '../api/client';
import { ResourceSshActions } from '../components/ResourceSshActions';
import { getResourceAvailability, MONITORING_REFRESH_MS } from '../api/monitoring';
import { getResource, getResourceHosts, resourceImageUrl } from '../api/inventory';
import { useRemote } from '../api/useRemote';
import { ErrorNotice, Loading } from '../components/Feedback';
import { formatDate, ResourceState } from '../components/ResourceState';
import { useSession } from '../auth/SessionProvider';
import { ResourceDiscoverySection } from '../components/ResourceDiscoverySection';
import { AvailabilityIndicator, availabilityUnconfirmed, resourceAvailability } from '../components/AvailabilityIndicator';
import { ResourceNetworks } from '../components/ResourceNetworks';
import { ResourceAvailabilitySection } from '../components/ResourceAvailabilitySection';
import { ResourceProxmoxSection } from '../components/ResourceProxmoxSection';
import { ResourceIdentifiersSection } from '../components/ResourceIdentifiersSection';
import type { Resource } from '../api/contracts';
import { supportsManualHosting } from '../api/contracts';

function resourceIdentity(id:string) {
  const value=id.toLowerCase().replace(/^urn:uuid:/,'').replace(/[{}-]/g,'');
  return /^[0-9a-f]{32}$/.test(value)?value:id;
}

export function ResourceDetailPage() {
  const { resourceId = '' } = useParams();
  // A real route identity change resets all local drafts, even if the next
  // resource is still loading. Refreshes of this UUID retain the mounted view.
  return <ResourceDetailView key={resourceIdentity(resourceId)} resourceId={resourceId}/>;
}

function ResourceDetailView({resourceId}:{resourceId:string}) {
  const { session } = useSession();
  const [identifiersRevision,setIdentifiersRevision] = useState(0);
  const [snapshot,setSnapshot] = useState<Resource|null>(null);
  const load = useCallback(async (signal: AbortSignal) => {
    const data=await getResource(resourceId,signal);
    if(resourceIdentity(data.id)!==resourceIdentity(resourceId))return invalidResponse();
    if(!signal.aborted)setSnapshot(data);
    return data;
  }, [resourceId]);
  const { result, retry } = useRemote(load);
  const accessDenied=result.status==='error'&&result.error instanceof ApiError&&[401,403,404].includes(result.error.status);
  const resource = accessDenied?null:result.status === 'success'?result.data:snapshot;
  const refreshing=result.status!=='success';
  function identifiersChanged() {
    setIdentifiersRevision(value => value + 1);
    retry();
  }
  return <>
    <Link className="back-link" to="/inventory">← Back to Inventory</Link>
    <div className="page-heading"><div><p className="eyebrow">RESOURCE DETAILS</p><div className="resource-title">
      <div className="resource-name-row">
        {resource?.has_image && <img className="resource-name-image" src={resourceImageUrl(resource.id)} alt={`Image of ${resource.display_name}`} />}
        <h1>{resource?.display_name || 'Resource'}</h1>
      </div>
      {resource && session.user?.roles.includes('monitoring_reader') &&
        <ResourceHeaderAvailability resourceId={resource.id} />}
    </div>
      <p className="muted">Identity and administrative information.</p></div>
      {resource && <div className="page-actions"><ResourceState value={resource.administrative_state} />
        {!refreshing && session.user?.roles.includes('inventory_editor') && resource.administrative_state !== 'archived' && !resource.archived_at
          && <Link className="button" to={'/inventory/' + encodeURIComponent(resource.id) + '/edit'}>Edit</Link>}</div>}</div>
    {result.status === 'loading' && <section className="surface"><Loading label="Loading resource…" /></section>}
    {result.status === 'error' && <ErrorNotice message={errorMessage(result.error)}
      retry={result.error instanceof ApiError && [403, 404].includes(result.error.status) ? undefined : retry} />}
    {resource && <div className="detail-grid">
      <section className="surface detail-panel"><h2>General information</h2>
        {resource.link && <p><a className="resource-link" href={resource.link} target="_blank" rel="noopener noreferrer">Open link</a></p>}
        <dl>
        <div><dt>Identifier</dt><dd className="identifier">{resource.id}</dd></div>
        <div><dt>Resource type</dt><dd><ResourceKind value={resource.resource_type} /></dd></div>
        {supportsManualHosting(resource.resource_type) && <ResourceHosts resourceId={resource.id} />}
        <div><dt>Administrative status</dt><dd><ResourceState value={resource.administrative_state} /></dd></div>
        <div><dt>Description</dt><dd className="preserve-lines">{resource.description || 'No description.'}</dd></div>
        <div><dt>Notes</dt><dd className="preserve-lines">{resource.notes || 'Sem notas.'}</dd></div>
        <div><dt>SSH alias</dt><dd>{resource.ssh_alias ? <ResourceSshActions key={resource.ssh_alias} alias={resource.ssh_alias} /> : 'No alias.'}</dd></div>
      </dl></section>
      <section className="surface detail-panel"><h2>Record</h2><dl>
        <div><dt>Created at</dt><dd>{formatDate(resource.created_at)}</dd></div>
        <div><dt>Updated at</dt><dd>{formatDate(resource.updated_at)}</dd></div>
        <div><dt>Archived at</dt><dd>{formatDate(resource.archived_at)}</dd></div>
        <div><dt>Record version</dt><dd>{resource.row_version}</dd></div>
      </dl></section>
      {resource.resource_type === 'virtual_machine' && result.status === 'success' &&
        <ResourceProxmoxSection key={resource.id} resourceId={resource.id} />}
      {resource.resource_type !== 'network' && <ResourceNetworks resourceId={resource.id}
        canEdit={!refreshing && resource.administrative_state === 'active' && !resource.archived_at &&
          (session.user?.roles.includes('inventory_editor') ?? false)} />}
      <ResourceDiscoverySection key={resource.id} resourceId={resource.id}/>
      <ResourceIdentifiersSection key={'identifiers-'+resource.id} resourceId={resource.id}
        archived={resource.administrative_state==='archived'||!!resource.archived_at} resourceRefreshing={refreshing} revision={identifiersRevision} onChanged={identifiersChanged}/>
      <ResourceAvailabilitySection key={'availability-'+resource.id} resourceId={resource.id}
        archived={resource.administrative_state==='archived'||!!resource.archived_at} resourceRefreshing={refreshing}
        identifiersRevision={identifiersRevision} onIdentifiersChanged={identifiersChanged}/>
      <section className="surface detail-panel attributes-panel"><h2>Attributes</h2>
        {Object.keys(resource.attributes).length ? <pre>{JSON.stringify(resource.attributes, null, 2)}</pre>
          : <p className="muted">No additional attributes.</p>}</section>
    </div>}
    <p className="context-note">Availability is tracked separately from administrative status.</p>
  </>;
}

function ResourceHosts({ resourceId }: { resourceId: string }) {
  const load = useCallback((signal: AbortSignal) => getResourceHosts(resourceId, signal), [resourceId]);
  const { result, retry } = useRemote(load);
  return <div><dt>Hosted on</dt><dd>
    {result.status === 'loading' && <Loading label="Loading hosting…" />}
    {result.status === 'error' && <ErrorNotice message={errorMessage(result.error)} retry={retry} />}
    {result.status === 'success' && (result.data.length === 0 ? 'No visible host.' :
      result.data.map((host, index) => <span key={host.id}>
        {index > 0 && ', '}
        <Link to={'/inventory/' + encodeURIComponent(host.id)}>{host.display_name}</Link>
      </span>))}
  </dd></div>;
}


function ResourceHeaderAvailability({ resourceId }: { resourceId: string }) {
  const load = useCallback((signal: AbortSignal) => getResourceAvailability(signal,resourceId), [resourceId]);
  const { result } = useRemote(load,MONITORING_REFRESH_MS);
  return <AvailabilityIndicator status={result.status === 'success'
    ? resourceAvailability(result.data.get(resourceId)) : availabilityUnconfirmed} />;
}
