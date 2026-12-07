import { Icon } from '../components/Icon';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useLocation, useSearchParams } from 'react-router';
import { useSession } from '../auth/SessionProvider';
import { getMonitoringScope, getOperations } from '../api/administration';
import { errorMessage } from '../api/client';
import { useRemote } from '../api/useRemote';
import { ErrorNotice, Loading } from '../components/Feedback';
import { DiscoveryPolicyPanel } from '../components/DiscoveryPolicyPanel';
import { formatDate } from '../components/ResourceState';

const discoveryStates = { READY:'Ready', STARTING:'Starting', BLOCKED:'Blocked', UNKNOWN:'Unconfirmed' };

export function AdministrationPage() {
  const { session } = useSession();
  const roles = session.user?.roles ?? [];
  const { hash } = useLocation();
  return <>
    <div className="page-heading"><h1>Administration</h1></div>
    {roles.includes('security_admin') ? <>
      <Operations canOpenResource={roles.includes('inventory_reader') || roles.includes('inventory_editor')} />
      {hash === '#monitoring-scope' && <MonitoringScope />}
      <DiscoveryPolicyPanel />
    </>
      : <ErrorNotice message="Administration requires the administrator role." />}
  </>;
}

function MonitoringScope() {
  const [params] = useSearchParams();
  const namespace = params.get('namespace');
  const section = useRef<HTMLElement>(null);
  const load = useCallback((signal: AbortSignal) => getMonitoringScope(namespace, signal), [namespace]);
  const { result, retry } = useRemote(load);
  useEffect(() => section.current?.scrollIntoView?.(), []);
  return <section ref={section} id="monitoring-scope" className="surface detail-panel">
    <h2>Monitoring scope</h2>
    <p>The installation defines the base networks and ports. The infrastructure restricts the worker’s outbound traffic.
      This page shows the controller policy. To authorize a target, open its resource page.</p>
    {result.status === 'loading' && <Loading label="Loading networks and ports…" />}
    {result.status === 'error' && <ErrorNotice message={errorMessage(result.error)} retry={retry} />}
    {result.status === 'success' && <>
      {result.data.namespace && <p>Namespace {result.data.namespace}</p>}
      {result.data.paused && <p>Network operations are paused.</p>}
      {result.data.rows.length ? <ul>{result.data.rows.map(({network,ports}) =>
        <li key={network}><strong>{network}</strong> · TCP {ports.join(', ')}</li>)}</ul>
        : <p>The controller has not confirmed the scope.</p>}
      <p>The installation checks the worker’s outbound rules. This view is read-only.</p>
    </>}
  </section>;
}

function Operations({canOpenResource}:{canOpenResource:boolean}) {
  const [page, setPage] = useState(1);
  const load = useCallback((signal:AbortSignal) => getOperations(page, signal), [page]);
  const { result, retry } = useRemote(load, 15_000);
  const data = result.status === 'success' ? result.data : null;
  const worker = data?.monitoring?.state;
  return <>
    {result.status === 'loading' && <Loading label="Loading services…" />}
    {result.status === 'error' && <ErrorNotice message={errorMessage(result.error)} retry={retry} />}
    {data && <>
      <section className="surface detail-panel monitoring-status" aria-labelledby="admin-services">
        <h2 id="admin-services">Services</h2>
        <dl className="admin-services">
          <div><dt>HTTPS {data.environment ?? ''}</dt><dd>{data.https === 'reachable' ? 'Responding' : 'Unconfirmed'}</dd></div>
          <div><dt><Link to="/discovery"><Icon name="discovery" /> Discovery</Link></dt><dd>{discoveryStates[data.discovery.state]}</dd>
            <dd>Mode {data.discovery.mode ?? 'unconfirmed'}</dd></div>
          <div><dt><Link to="/monitoring"><Icon name="monitoring" /> Continuous Monitoring</Link></dt>
            <dd>{worker === 'leader_present' ? 'Active · leader detected' : worker === 'inactive' ? 'Stopped · no leader' : 'Unconfirmed'}</dd>
            {data.monitoring?.network_paused && <dd>Network operations paused</dd>}</div>
        </dl>
        <p className="muted">Refreshes every 15 seconds{data.monitoring?.observed_at ? ' · Monitoring observed at ' + formatDate(data.monitoring.observed_at) : ''}</p>
      </section>
      <section className="surface detail-panel monitoring-status" aria-labelledby="admin-environment">
        <h2 id="admin-environment">Environment</h2>
        <dl className="admin-services">
          <div><dt>Running environment</dt><dd>{data.environment ?? 'Unconfirmed'}</dd></div>
          <div><dt>Published version</dt><dd>{data.version ?? 'No published version'}</dd></div>
        </dl>
      </section>
      <section className="surface detail-panel monitoring-status" aria-labelledby="admin-targets">
        <h2 id="admin-targets">Authorized Monitoring targets</h2>
        <Link className="resource-link" to="/admin#monitoring-scope"><Icon name="settings" /> View networks and ports in scope</Link>
        {data.monitoring_targets === null ? <p>Could not confirm the list of authorized targets.</p>
          : data.monitoring_targets.length === 0 ? <p>No authorized targets.</p>
          : <ul>{data.monitoring_targets.map(target => <li key={target.check_id}>
            <strong>{target.ipv4}:{target.port}</strong> · TCP · {target.namespace}
          </li>)}</ul>}
      </section>
      <section className="surface detail-panel" aria-labelledby="admin-checks">
        <h2 id="admin-checks">Check configuration</h2>
        {data.checks === null ? <p>Could not confirm check configuration.</p>
          : <CheckConfiguration data={data.checks} setPage={setPage} canOpenResource={canOpenResource} />}
      </section>
    </>}
  </>;
}

type CheckPage = NonNullable<Awaited<ReturnType<typeof getOperations>>['checks']>;
function CheckConfiguration({data, setPage, canOpenResource}:{
  data:CheckPage; setPage:(page:number)=>void; canOpenResource:boolean;
}) {
  const { page } = data;
  if (data.total === 0) return <p>No checks configured.</p>;
  return <>
    <div className="table-scroll"><table>
      <caption className="sr-only">Check configuration</caption>
      <thead><tr><th>Resource</th><th>TCP target</th><th>Configuration</th><th>Interval</th><th>Timeout</th></tr></thead>
      <tbody>{data.items.map(check => <tr key={check.id}>
        <td>{canOpenResource ? <Link className="resource-link" to={'/inventory/'+encodeURIComponent(check.resource_id)+'#disponibilidade'}><Icon name="details" /> {check.resource_name}</Link> : check.resource_name}</td>
        <td>{check.ipv4}:{check.port}</td><td>{check.enabled ? 'Enabled' : 'Disabled'}</td>
        <td>{check.interval_seconds} s</td><td>{check.timeout_ms} ms</td>
      </tr>)}</tbody>
    </table></div>
    <div className="pagination">
      <p>Page {page} · {data.total} checks</p>
      <div>
        <button className="button button-secondary" disabled={page <= 1} onClick={() => setPage(page - 1)}><Icon name="previous" /> Previous</button>
        <button className="button button-secondary" disabled={page * data.per_page >= data.total} onClick={() => setPage(page + 1)}><Icon name="next" /> Next</button>
      </div>
    </div>
  </>;
}
