import { useCallback, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { ApiError, errorMessage } from '../api/client';
import { resourceTypeLabel, type Resource } from '../api/contracts';
import { getResource, getResourceHosts, getResources } from '../api/inventory';
import { getChecks, type Check } from '../api/monitoring';
import { useRemote } from '../api/useRemote';
import { useSession } from '../auth/SessionProvider';
import { ErrorNotice, Loading } from '../components/Feedback';
import { ResourceProxmoxSection } from '../components/ResourceProxmoxSection';
import { formatDate } from '../components/ResourceState';

function resourceUrl(resource: Resource) {
  return '/inventory/' + encodeURIComponent(resource.id);
}

export function InventoryMapPage() {
  const { session } = useSession();
  const [params] = useSearchParams();
  const resourceId = params.get('resource');
  const canRead = session.user?.roles.some(role => role === 'inventory_reader' || role === 'inventory_editor');
  return <>
    <Link className="back-link" to="/inventory">← Voltar ao inventário</Link>
    <div className="page-heading"><div><h1>Mapa do Inventário</h1>
      <p className="muted">Recursos e relações de alojamento registadas.</p></div></div>
    {!canRead && <ErrorNotice message="Sem permissão para consultar o Inventário." />}
    {canRead && (resourceId ? <FocusedMap key={resourceId} resourceId={resourceId} /> : <EcengMap />)}
  </>;
}

function FocusedMap({ resourceId }: { resourceId: string }) {
  const load = useCallback((signal: AbortSignal) => getResource(resourceId, signal), [resourceId]);
  const { result, retry } = useRemote(load);
  if (result.status === 'loading') return <Loading label="A carregar o recurso…" />;
  if (result.status === 'error') return <ErrorNotice message={errorMessage(result.error)} retry={retry} />;
  return <HostingMap key={result.data.id} resource={result.data} />;
}

function EcengMap() {
  const load = useCallback((signal: AbortSignal) =>
    getResources({ name: 'ecEng', page: 1, per_page: 2, administrative_state: 'active' }, signal), []);
  const { result, retry } = useRemote(load);
  if (result.status === 'loading') return <Loading label="A carregar o ecEng…" />;
  if (result.status === 'error') return <ErrorNotice message={errorMessage(result.error)} retry={retry} />;
  const [resource] = result.data.items;
  if (result.data.total !== 1 || !resource) {
    return <section className="surface detail-panel">
      <h2>{result.data.total === 0 ? 'ecEng ausente do inventário' : 'Identificação do ecEng por confirmar'}</h2>
      <p className="muted">{result.data.total === 0
        ? 'Não foi encontrado um recurso ativo com o nome ecEng.'
        : 'Existe mais de um recurso ativo com o nome ecEng.'}</p>
    </section>;
  }
  return <HostingMap key={resource.id} resource={resource} />;
}

interface HostingBranch {
  host: Resource;
  parents: Resource[];
  parentsUnavailable: boolean;
}

function HostingEdge({ guest }: { guest: Resource }) {
  return <div className="inventory-map-edge"><span>Aloja</span><span aria-hidden="true">↓</span>
    <span className="sr-only"> {guest.display_name}</span></div>;
}

function HostingMap({ resource }: { resource: Resource }) {
  const { session } = useSession();
  const [selectedId, select] = useState(resource.id);
  const load = useCallback(async (signal: AbortSignal): Promise<HostingBranch[]> => {
    const hosts = await getResourceHosts(resource.id, signal);
    return Promise.all(hosts.map(async host => {
      try {
        const parents = await getResourceHosts(host.id, signal);
        return { host, parents: parents.filter(parent => parent.id !== resource.id && parent.id !== host.id),
          parentsUnavailable: false };
      } catch (error) {
        if (signal.aborted || error instanceof ApiError && error.status === 401) throw error;
        return { host, parents: [], parentsUnavailable: true };
      }
    }));
  }, [resource.id]);
  const { result, retry } = useRemote(load);
  const branches = result.status === 'success' ? result.data : [];
  const selected = branches.flatMap(({ host, parents }) => [host, ...parents])
    .find(item => item.id === selectedId) ?? resource;
  function node(item: Resource) {
    return <button key={item.id} className="inventory-map-node" type="button"
      aria-pressed={selected.id === item.id} onClick={() => select(item.id)}>
      <strong>{item.display_name}</strong><span>{resourceTypeLabel(item.resource_type)}</span>
    </button>;
  }
  return <div className="inventory-map-layout">
    <section className="surface detail-panel" aria-label="Relações de alojamento">
      {result.status === 'loading' && <Loading label="A carregar as relações…" />}
      {result.status === 'error' &&
        <ErrorNotice message="Não foi possível consultar o alojamento." retry={retry} />}
      {branches.some(branch => branch.parentsUnavailable) &&
        <ErrorNotice message="Não foi possível consultar todo o alojamento." retry={retry} />}
      <div className="inventory-map-graph">
        {branches.length > 0 && <>
          <div className="inventory-map-hosts">
            {branches.map(({ host, parents }) => <div key={host.id} className="inventory-map-branch">
              {parents.length > 0 && <>
                <div className="inventory-map-hosts">{parents.map(node)}</div>
                <HostingEdge guest={host} />
              </>}
              {node(host)}
            </div>)}
          </div>
          <HostingEdge guest={resource} />
        </>}
        {node(resource)}
        {result.status === 'success' && !branches.length && <p className="muted">Alojamento por confirmar</p>}
      </div>
    </section>
    <section className="surface detail-panel inventory-map-detail" aria-labelledby="map-selected">
      <h2 id="map-selected" aria-live="polite">{selected.display_name}</h2>
      <p className="muted">{resourceTypeLabel(selected.resource_type)}</p>
      <Link className="resource-link" to={resourceUrl(selected)}>Abrir ficha de {selected.display_name}</Link>
      {selected.resource_type === 'virtual_machine' &&
        <ResourceProxmoxSection key={'proxmox-' + selected.id} resourceId={selected.id} compact />}
      {session.user?.roles.includes('monitoring_reader') && <MapAvailability key={'checks-' + selected.id} resource={selected} />}
    </section>
  </div>;
}

function availability(check: Check) {
  if (check.effective_state === 'disabled') return ['Desabilitado', 'neutral'];
  if (check.effective_state === 'blocked') return ['Bloqueado', 'neutral'];
  if (check.freshness === 'stale') return ['Desatualizado', 'neutral'];
  if (check.freshness === 'clock_uncertain') return ['Hora por confirmar', 'neutral'];
  if (!check.last_result) return ['Sem resultados', 'neutral'];
  if (check.effective_state === 'up' && check.freshness === 'fresh') return ['Disponível', 'up'];
  if (check.effective_state === 'down' && check.freshness === 'fresh') return ['Indisponível', 'down'];
  return ['Por confirmar', 'neutral'];
}

const freshnessLabels = {
  fresh: 'Atual',
  stale: 'Desatualizado',
  never_observed: 'Sem observação válida',
  clock_uncertain: 'Hora por confirmar',
};

function MapAvailability({ resource }: { resource: Resource }) {
  const [page, setPage] = useState(1);
  const load = useCallback((signal: AbortSignal) => getChecks(resource.id, page, signal), [resource.id, page]);
  const { result, retry } = useRemote(load);
  if (result.status === 'error' && result.error instanceof ApiError && result.error.status === 403) return null;
  const data = result.status === 'success' ? result.data : null;
  return <div className="inventory-map-availability">
    <h3>Disponibilidade</h3>
    {result.status === 'loading' && <Loading label="A carregar os checks…" />}
    {result.status === 'error' && <ErrorNotice message={errorMessage(result.error)} retry={retry} />}
    {data && (data.items.length ? <ul>
      {data.items.map(check => {
        const [label, tone] = availability(check);
        const completedAt = check.last_result?.completed_at;
        return <li key={check.id}>
          <div className="inventory-map-check"><strong>TCP {check.ipv4}:{check.port}</strong>
            <span className="inventory-map-status" data-tone={tone}>{label}</span></div>
          <dl>{tone === 'neutral' && check.confirmed_state !== 'unknown' &&
            <div><dt>Estado confirmado</dt><dd>{check.confirmed_state === 'up' ? 'Disponível' : 'Indisponível'}</dd></div>}
            <div><dt>Frescura</dt><dd>{freshnessLabels[check.freshness]}</dd></div>
            <div><dt>Último resultado</dt><dd>{typeof completedAt === 'string'
              ? <time dateTime={completedAt}>{formatDate(completedAt)}</time> : 'Sem resultados'}</dd></div></dl>
        </li>;
      })}
    </ul> : <p className="muted">Sem checks configurados.</p>)}
    {data && data.total > data.per_page && <div className="inventory-map-pages">
      <button className="button button-secondary button-small" disabled={page === 1} onClick={() => setPage(page - 1)}>Anterior</button>
      <button className="button button-secondary button-small" disabled={page * data.per_page >= data.total}
        onClick={() => setPage(page + 1)}>Seguinte</button>
    </div>}
  </div>;
}
