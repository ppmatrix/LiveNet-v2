import { useCallback, useState } from 'react';
import { Link } from 'react-router';
import { errorMessage } from '../api/client';
import { getOverview, MONITORING_REFRESH_MS } from '../api/monitoring';
import type { Overview, OverviewCheck } from '../api/monitoring';
import { useRemote } from '../api/useRemote';
import { ErrorNotice, Loading } from '../components/Feedback';
import { formatDate } from '../components/ResourceState';

const counts: [keyof Overview['summary'], string][] = [
  ['total', 'Total de checks'], ['enabled', 'Habilitados'], ['disabled', 'Desabilitados'],
  ['connected', 'Última ligação estabelecida'], ['failed', 'Última execução com falha'], ['no_results', 'Sem resultados'],
];

const states: Record<OverviewCheck['effective_state'], string> = {
  up: 'Disponível', down: 'Indisponível', stale: 'Sem observação recente',
  unknown: 'Desconhecido', disabled: 'Desabilitado', blocked: 'Bloqueado',
};

const availability = (id: string) => '/inventory/' + encodeURIComponent(id) + '#disponibilidade';

function executionBlock(check: OverviewCheck, service: Overview['service']): string | null {
  if (!check.enabled) return null;
  if (check.authorized === false) return 'Não executável · destino não autorizado';
  if (check.operational_condition === 'blocked_resource') return 'Não executável · recurso bloqueado';
  if (check.operational_condition === 'blocked_target') return 'Não executável · associação IPv4 bloqueada';
  if (service.network_paused) return 'Não executável · operações de rede pausadas';
  if (service.state === 'inactive') return 'Não executável · worker parado';
  if (check.operational_condition === 'blocked_controller') return 'Não executável · controlador indisponível';
  return null;
}

export function MonitoringPage() {
  const [page, setPage] = useState(1);
  const load = useCallback((signal: AbortSignal) => getOverview(page, signal), [page]);
  const { result, retry } = useRemote(load, MONITORING_REFRESH_MS);

  return <>
    <div className="page-heading">
      <h1>Monitorização</h1>
      <button className="button button-secondary" disabled={result.status === 'loading'} onClick={retry}>Atualizar</button>
    </div>
    {result.status === 'loading' && <Loading label="A carregar monitorização…" />}
    {result.status === 'error' && <ErrorNotice message={errorMessage(result.error)} />}
    {result.status === 'success' && <>
      <div className="surface detail-panel monitoring-status">
        <p><strong>{result.data.service.state === 'leader_present' ? 'Worker ativo · liderança detetada' : 'Worker parado · sem liderança'}</strong></p>
        <p className="muted">Observado em {formatDate(result.data.service.observed_at)} · atualização a cada 15 s</p>
        {result.data.service.network_paused && <p>Operações de rede pausadas pelo controlador.</p>}
      </div>
      <dl className="monitoring-summary" aria-label="Resumo global">
        {counts.map(([key, label]) => <div className="surface" key={key}><dt>{label}</dt><dd>{result.data.summary[key]}</dd></div>)}
      </dl>
      <section className="surface" aria-label="Checks configurados">
        {result.data.total === 0 ? <div className="empty-state"><h2>Sem checks configurados</h2><p>Adicione um check na secção Disponibilidade de um recurso.</p><Link to="/inventory">Abrir inventário</Link></div>
          : <>
            <div className="table-scroll">
              <table>
                <caption className="sr-only">Checks configurados</caption>
                <thead><tr><th>Recurso</th><th>Destino</th><th>Tipo</th><th>Estado atual</th><th>Configuração</th><th>Autorização do destino</th><th>Última execução</th><th>Duração</th><th>Intervalo</th></tr></thead>
                <tbody>{result.data.items.map(check => {
                  const blocked = executionBlock(check, result.data.service);
                  return <tr key={check.id}>
                  <td><Link className="resource-link" to={availability(check.resource_id)}>{check.resource_name}</Link></td>
                  <td>{check.ipv4}:{check.port}</td><td>TCP</td>
                  <td><span className={blocked || check.effective_state === 'down' || check.effective_state === 'blocked' ? 'state state-disabled' : 'state'}>{blocked ?? states[check.effective_state]}</span></td>
                  <td>{check.enabled ? 'Habilitado' : 'Desabilitado'}</td>
                  <td>{check.authorized === null ? 'Por confirmar' : check.authorized ? 'Autorizado' : 'Não autorizado'}</td>
                  <td>{typeof check.last_result?.completed_at === 'string' ? formatDate(check.last_result.completed_at) : 'Sem resultados'}</td>
                  <td>{typeof check.last_result?.duration_ms === 'number' ? check.last_result.duration_ms + ' ms' : '—'}</td>
                  <td>{check.interval_seconds} s</td>
                </tr>;
                })}</tbody>
              </table>
            </div>
            {result.data.items.length === 0 && <p className="surface-message">Sem checks nesta página.</p>}
            <div className="pagination">
              <p>Página {page} · {result.data.total} checks</p>
              <div>
                <button className="button button-secondary" disabled={page <= 1} onClick={() => setPage(page - 1)}>Anterior</button>
                <button className="button button-secondary" disabled={page * result.data.per_page >= result.data.total} onClick={() => setPage(page + 1)}>Seguinte</button>
              </div>
            </div>
          </>}
      </section>
      <section className="surface detail-panel monitoring-events" aria-labelledby="monitoring-events-title">
        <h2 id="monitoring-events-title">Eventos recentes</h2>
        {result.data.events.length === 0 ? <p className="muted">Sem eventos de indisponibilidade ou recuperação.</p>
          : <ul>{result.data.events.map(event => <li key={event.id}>
            <strong>{event.after_state === 'down' ? 'Indisponibilidade' : 'Recuperação'}</strong>{' · '}
            <Link to={availability(event.resource_id)}>{event.resource_name}</Link>{' · '}
            {event.ipv4}:{event.port} · {formatDate(event.occurred_at)}
          </li>)}</ul>}
      </section>
    </>}
  </>;
}
