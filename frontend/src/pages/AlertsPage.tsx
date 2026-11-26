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
  const load = useCallback((signal: AbortSignal) => getAlerts(page, filters, signal), [page, filters]);
  const { result, retry } = useRemote(load, 15_000);
  const data = result.status === 'success' ? result.data : null;
  const outages = data?.problems.filter(problem => problem.kind === 'outage').length ?? 0;

  return <>
    <div className="page-heading">
      <h1>Alertas e Eventos</h1>
      <button className="button button-secondary" onClick={retry} disabled={result.status === 'loading'}>Atualizar</button>
    </div>
    <div className="surface monitoring-status">
      <form className="filters alerts-filters" aria-label="Filtros" onSubmit={e => {
        e.preventDefault();
        setPage(1);
        setFilters({ ...draft });
      }}>
        <div>
          <label htmlFor="alerts-resource">Recurso</label>
          <select id="alerts-resource" value={draft.resource_id} onChange={e => setDraft({ ...draft, resource_id: e.target.value })}>
            <option value="">Todos os recursos</option>
            {!data && draft.resource_id && <option value={draft.resource_id}>Recurso selecionado</option>}
            {data?.resources.map(resource => <option value={resource.id} key={resource.id}>{resource.display_name}</option>)}
          </select>
        </div>
        <div>
          <label htmlFor="alerts-kind">Tipo de evento</label>
          <select id="alerts-kind" value={draft.kind} onChange={e => setDraft({ ...draft, kind: e.target.value })}>
            <option value="">Todos os tipos</option>
            <option value="outage">Indisponibilidade</option>
            <option value="recovery">Recuperação</option>
          </select>
        </div>
        <div>
          <label htmlFor="alerts-from">De (UTC)</label>
          <input id="alerts-from" type="date" value={draft.from} max={draft.to || undefined}
            onChange={e => setDraft({ ...draft, from: e.target.value })} />
        </div>
        <div>
          <label htmlFor="alerts-to">Até (UTC)</label>
          <input id="alerts-to" type="date" value={draft.to} min={draft.from || undefined}
            onChange={e => setDraft({ ...draft, to: e.target.value })} />
        </div>
        <button className="button" type="submit">Aplicar filtros</button>
      </form>
    </div>
    {result.status === 'loading' && <Loading label="A carregar alertas e eventos…" />}
    {result.status === 'error' && <ErrorNotice message={errorMessage(result.error)} />}
    {data && <>
      <section className="surface detail-panel monitoring-status" aria-labelledby="alerts-problems">
        <h2 id="alerts-problems">Problemas atuais</h2>
        {data.service.state === 'inactive' && <p><strong>Worker parado.</strong> A disponibilidade atual dos destinos não pode ser confirmada.</p>}
        {data.service.network_paused && <p>Operações de rede pausadas pelo controlador.</p>}
        <p>{outages} {outages === 1 ? 'indisponível' : 'indisponíveis'} · {data.problems.length - outages} sem observação válida ou recente</p>
        {data.problems.length === 0 ? <p className="muted">Sem problemas registados para os recursos selecionados.</p>
          : <div className="table-scroll"><table>
            <caption className="sr-only">Problemas atuais</caption>
            <thead><tr><th>Recurso</th><th>Destino</th><th>Estado</th><th>Última observação válida</th></tr></thead>
            <tbody>{data.problems.map(problem => <tr key={problem.check_id}>
              <td><Link className="resource-link" to={resourceLink(problem.resource_id)}>{problem.resource_name}</Link></td>
              <td>{problem.ipv4}:{problem.port}</td>
              <td><span className={problem.kind === 'outage' ? 'state state-disabled' : 'state state-unknown'}>{problemLabels[problem.kind]}</span></td>
              <td>{formatDate(problem.last_observation_at)}</td>
            </tr>)}</tbody>
          </table></div>}
      </section>
      <section className="surface detail-panel" aria-labelledby="alerts-events">
        <h2 id="alerts-events">Histórico de eventos</h2>
        <p className="context-note">Mais recentes primeiro. Tipo e período filtram apenas o histórico.</p>
        {data.events.length === 0 ? <p className="muted">Sem eventos para os filtros selecionados.</p>
          : <div className="table-scroll"><table>
            <caption className="sr-only">Histórico de eventos</caption>
            <thead><tr><th>Data</th><th>Tipo</th><th>Recurso</th><th>Destino</th></tr></thead>
            <tbody>{data.events.map(event => <tr key={event.id}>
              <td>{formatDate(event.occurred_at)}</td>
              <td>{event.after_state === 'down' ? 'Indisponibilidade' : 'Recuperação'}</td>
              <td><Link className="resource-link" to={resourceLink(event.resource_id)}>{event.resource_name}</Link></td>
              <td>{event.ipv4}:{event.port}</td>
            </tr>)}</tbody>
          </table></div>}
        <div className="pagination">
          <p>Página {page} · {data.total} eventos</p>
          <div>
            <button className="button button-secondary" disabled={page <= 1} onClick={() => setPage(page - 1)}>Anterior</button>
            <button className="button button-secondary" disabled={page * data.per_page >= data.total} onClick={() => setPage(page + 1)}>Seguinte</button>
          </div>
        </div>
      </section>
    </>}
  </>;
}
