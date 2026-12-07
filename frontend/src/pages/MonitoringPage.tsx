import { Icon } from '../components/Icon';
import { useCallback, useState } from 'react';
import { Link } from 'react-router';
import { errorMessage } from '../api/client';
import { getOverview, MONITORING_REFRESH_MS } from '../api/monitoring';
import type { Overview, OverviewCheck } from '../api/monitoring';
import { useRemote } from '../api/useRemote';
import { ErrorNotice, Loading } from '../components/Feedback';
import { formatDate } from '../components/ResourceState';

const counts: [keyof Overview['summary'], string][] = [
  ['total', 'Total checks'], ['enabled', 'Enabled'], ['disabled', 'Disabled'],
  ['connected', 'Last successful connection'], ['failed', 'Last failed run'], ['no_results', 'No results'],
];

const states: Record<OverviewCheck['effective_state'], string> = {
  up: 'Available', down: 'Unavailable', stale: 'No recent observation',
  unknown: 'Unknown', disabled: 'Disabled', blocked: 'Blocked',
};

const availability = (id: string) => '/inventory/' + encodeURIComponent(id) + '#disponibilidade';

function executionBlock(check: OverviewCheck, service: Overview['service']): string | null {
  if (!check.enabled) return null;
  if (check.authorized === false) return 'Cannot run · target unauthorized';
  if (check.operational_condition === 'blocked_resource') return 'Cannot run · resource blocked';
  if (check.operational_condition === 'blocked_target') return 'Cannot run · IPv4 association blocked';
  if (service.network_paused) return 'Cannot run · network operations paused';
  if (service.state === 'inactive') return 'Cannot run · worker stopped';
  if (check.operational_condition === 'blocked_controller') return 'Cannot run · controller unavailable';
  return null;
}

export function MonitoringPage() {
  const [page, setPage] = useState(1);
  const load = useCallback((signal: AbortSignal) => getOverview(page, signal), [page]);
  const { result, retry } = useRemote(load, MONITORING_REFRESH_MS);

  return <>
    <div className="page-heading">
      <h1>Monitoring</h1>
      <button className="button button-secondary" disabled={result.status === 'loading'} onClick={retry}><Icon name="refresh" /> Refresh</button>
    </div>
    {result.status === 'loading' && <Loading label="Loading Monitoring…" />}
    {result.status === 'error' && <ErrorNotice message={errorMessage(result.error)} />}
    {result.status === 'success' && <>
      <div className="surface detail-panel monitoring-status">
        <p><strong>{result.data.service.state === 'leader_present' ? 'Worker active · leader detected' : 'Worker stopped · no leader'}</strong></p>
        <p className="muted">Observed at {formatDate(result.data.service.observed_at)} · refreshes every 15 seconds</p>
        {result.data.service.network_paused && <p>The controller has paused network operations.</p>}
      </div>
      <dl className="monitoring-summary" aria-label="Overview">
        {counts.map(([key, label]) => <div className="surface" key={key}><dt>{label}</dt><dd>{result.data.summary[key]}</dd></div>)}
      </dl>
      <section className="surface" aria-label="Configured checks">
        {result.data.total === 0 ? <div className="empty-state"><h2>No checks configured</h2><p>Add a check under Availability on a resource page.</p><Link to="/inventory"><Icon name="inventory" /> Open Inventory</Link></div>
          : <>
            <div className="table-scroll">
              <table>
                <caption className="sr-only">Configured checks</caption>
                <thead><tr><th>Resource</th><th>Target</th><th>Type</th><th>Current status</th><th>Configuration</th><th>Target authorization</th><th>Last run</th><th>Duration</th><th>Interval</th></tr></thead>
                <tbody>{result.data.items.map(check => {
                  const blocked = executionBlock(check, result.data.service);
                  return <tr key={check.id}>
                  <td><Link className="resource-link" to={availability(check.resource_id)}><Icon name="details" /> {check.resource_name}</Link></td>
                  <td>{check.ipv4}:{check.port}</td><td>TCP</td>
                  <td><span className={blocked || check.effective_state === 'down' || check.effective_state === 'blocked' ? 'state state-disabled' : 'state'}>{blocked ?? states[check.effective_state]}</span></td>
                  <td>{check.enabled ? 'Enabled' : 'Disabled'}</td>
                  <td>{check.authorized === null ? 'Unconfirmed' : check.authorized ? 'Authorized' : 'Unauthorized'}</td>
                  <td>{typeof check.last_result?.completed_at === 'string' ? formatDate(check.last_result.completed_at) : 'No results'}</td>
                  <td>{typeof check.last_result?.duration_ms === 'number' ? check.last_result.duration_ms + ' ms' : '—'}</td>
                  <td>{check.interval_seconds} s</td>
                </tr>;
                })}</tbody>
              </table>
            </div>
            {result.data.items.length === 0 && <p className="surface-message">No checks on this page.</p>}
            <div className="pagination">
              <p>Page {page} · {result.data.total} checks</p>
              <div>
                <button className="button button-secondary" disabled={page <= 1} onClick={() => setPage(page - 1)}><Icon name="previous" /> Previous</button>
                <button className="button button-secondary" disabled={page * result.data.per_page >= result.data.total} onClick={() => setPage(page + 1)}><Icon name="next" /> Next</button>
              </div>
            </div>
          </>}
      </section>
      <section className="surface detail-panel monitoring-events" aria-labelledby="monitoring-events-title">
        <h2 id="monitoring-events-title">Recent events</h2>
        {result.data.events.length === 0 ? <p className="muted">No outage or recovery events.</p>
          : <ul>{result.data.events.map(event => <li key={event.id}>
            <strong>{event.after_state === 'down' ? 'Outage' : 'Recovery'}</strong>{' · '}
            <Link to={availability(event.resource_id)}><Icon name="details" /> {event.resource_name}</Link>{' · '}
            {event.ipv4}:{event.port} · {formatDate(event.occurred_at)}
          </li>)}</ul>}
      </section>
    </>}
  </>;
}
