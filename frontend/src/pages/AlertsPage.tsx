import { Icon } from '../components/Icon';
import { useCallback, useState } from 'react';
import { Link } from 'react-router';
import { errorMessage } from '../api/client';
import { getAlerts, problemLabels } from '../api/monitoring';
import type { AlertFilters } from '../api/monitoring';
import { useRemote } from '../api/useRemote';
import { ErrorNotice, Loading } from '../components/Feedback';
import { formatDate } from '../components/ResourceState';

const initial: AlertFilters = { resource_id: '', kind: '', from: '', to: '' };
const resourceLink = (id: string) => '/inventory/' + encodeURIComponent(id) + '#disponibilidade';

export function AlertsPage() {
  const [draft, setDraft] = useState(initial);
  const [filters, setFilters] = useState(initial);
  const [page, setPage] = useState(1);
  const [dateError, setDateError] = useState(false);
  const load = useCallback((signal: AbortSignal) => getAlerts(page, filters, signal), [page, filters]);
  const { result, retry } = useRemote(load, 15_000);
  const data = result.status === 'success' ? result.data : null;
  const outages = data?.problems.filter(problem => problem.kind === 'outage').length ?? 0;

  return <>
    <div className="page-heading">
      <h1>Alerts and Events</h1>
      <button className="button button-secondary" onClick={retry} disabled={result.status === 'loading'}><Icon name="refresh" /> Refresh</button>
    </div>
    <div className="surface monitoring-status">
      <form className="filters alerts-filters" aria-label="Filters" noValidate onSubmit={e => {
        e.preventDefault();
        const invalid = Boolean(draft.from && draft.to && draft.from > draft.to);
        setDateError(invalid);
        if (invalid) return;
        setPage(1);
        setFilters({ ...draft });
      }}>
        <div>
          <label htmlFor="alerts-resource">Resource</label>
          <select id="alerts-resource" value={draft.resource_id} onChange={e => setDraft({ ...draft, resource_id: e.target.value })}>
            <option value="">All resources</option>
            {!data && draft.resource_id && <option value={draft.resource_id}>Selected resource</option>}
            {data?.resources.map(resource => <option value={resource.id} key={resource.id}>{resource.display_name}</option>)}
          </select>
        </div>
        <div>
          <label htmlFor="alerts-kind">Event type</label>
          <select id="alerts-kind" value={draft.kind} onChange={e => setDraft({ ...draft, kind: e.target.value })}>
            <option value="">All types</option>
            <option value="outage">Outage</option>
            <option value="recovery">Recovery</option>
          </select>
        </div>
        <div>
          <label htmlFor="alerts-from">From (UTC)</label>
          <input id="alerts-from" type="date" value={draft.from} max={draft.to || undefined}
            onChange={e => setDraft({ ...draft, from: e.target.value })} />
        </div>
        <div>
          <label htmlFor="alerts-to">To (UTC)</label>
          <input id="alerts-to" type="date" value={draft.to} min={draft.from || undefined}
            onChange={e => setDraft({ ...draft, to: e.target.value })} />
        </div>
        <button className="button" type="submit"><Icon name="filters" /> Apply filters</button>
        {dateError && <p className="field-error" role="alert">Choose an end date on or after the start date.</p>}
      </form>
    </div>
    {result.status === 'loading' && <Loading label="Loading alerts and events…" />}
    {result.status === 'error' && <ErrorNotice message={errorMessage(result.error)} />}
    {data && <>
      <section className="surface detail-panel monitoring-status" aria-labelledby="alerts-problems">
        <h2 id="alerts-problems">Current issues</h2>
        {data.service.state === 'inactive' && <p><strong>Worker stopped.</strong> Could not confirm current target availability.</p>}
        {data.service.network_paused && <p>The controller has paused network operations.</p>}
        <p>{outages} unavailable · {data.problems.length - outages} without a recent, valid observation</p>
        {data.problems.length === 0 ? <p className="muted">No issues recorded for the selected resources.</p>
          : <div className="table-scroll"><table>
            <caption className="sr-only">Current issues</caption>
            <thead><tr><th>Resource</th><th>Target</th><th>Status</th><th>Last valid observation</th></tr></thead>
            <tbody>{data.problems.map(problem => <tr key={problem.check_id}>
              <td><Link className="resource-link" to={resourceLink(problem.resource_id)}><Icon name="details" /> {problem.resource_name}</Link></td>
              <td>{problem.ipv4}:{problem.port}</td>
              <td><span className={problem.kind === 'outage' ? 'state state-disabled' : 'state state-unknown'}>{problemLabels[problem.kind]}</span></td>
              <td>{formatDate(problem.last_observation_at)}</td>
            </tr>)}</tbody>
          </table></div>}
      </section>
      <section className="surface detail-panel" aria-labelledby="alerts-events">
        <h2 id="alerts-events">Event history</h2>
        <p className="context-note">Newest first. Event type and date filters apply to this history.</p>
        {data.events.length === 0 ? <p className="muted">No events match these filters.</p>
          : <div className="table-scroll"><table>
            <caption className="sr-only">Event history</caption>
            <thead><tr><th>Date</th><th>Type</th><th>Resource</th><th>Target</th></tr></thead>
            <tbody>{data.events.map(event => <tr key={event.id}>
              <td>{formatDate(event.occurred_at)}</td>
              <td>{event.after_state === 'down' ? 'Outage' : 'Recovery'}</td>
              <td><Link className="resource-link" to={resourceLink(event.resource_id)}><Icon name="details" /> {event.resource_name}</Link></td>
              <td>{event.ipv4}:{event.port}</td>
            </tr>)}</tbody>
          </table></div>}
        <div className="pagination">
          <p>Page {page} · {data.total} events</p>
          <div>
            <button className="button button-secondary" disabled={page <= 1} onClick={() => setPage(page - 1)}><Icon name="previous" /> Previous</button>
            <button className="button button-secondary" disabled={page * data.per_page >= data.total} onClick={() => setPage(page + 1)}><Icon name="next" /> Next</button>
          </div>
        </div>
      </section>
    </>}
  </>;
}
