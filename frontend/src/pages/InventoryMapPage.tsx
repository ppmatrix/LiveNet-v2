import { useCallback, useId, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { ApiError, errorMessage } from '../api/client';
import { resourceTypeLabel } from '../api/contracts';
import { getHostingMap, getResource, type HostingMapData, type MapResource } from '../api/inventory';
import { getChecks, type Check } from '../api/monitoring';
import { useRemote } from '../api/useRemote';
import { useSession } from '../auth/SessionProvider';
import { ErrorNotice, Loading } from '../components/Feedback';
import { ResourceProxmoxSection } from '../components/ResourceProxmoxSection';
import { formatDate } from '../components/ResourceState';

function resourceUrl(resource: MapResource) {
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
      <p className="muted">Recursos e relações de alojamento registadas.</p></div>
      {canRead && resourceId && <div className="page-actions">
        <Link className="button button-secondary" to="/inventory/map">Ver mapa completo</Link>
      </div>}
    </div>
    {!canRead && <ErrorNotice message="Sem permissão para consultar o Inventário." />}
    {canRead && (resourceId ? <FocusedMap key={resourceId} resourceId={resourceId} /> : <HostingTreeMap />)}
  </>;
}

function FocusedMap({ resourceId }: { resourceId: string }) {
  const load = useCallback((signal: AbortSignal) => getResource(resourceId, signal), [resourceId]);
  const { result, retry } = useRemote(load);
  if (result.status === 'loading') return <Loading label="A carregar o recurso…" />;
  if (result.status === 'error') return <ErrorNotice message={errorMessage(result.error)} retry={retry} />;
  return <HostingTreeMap key={result.data.id} focused={result.data} />;
}

interface HostingTree {
  key: string;
  resource: MapResource;
  guests: HostingTree[];
}

function hostingTrees({ resources, edges }: HostingMapData): HostingTree[] {
  const byId = new Map(resources.map(resource => [resource.id, resource]));
  const guestsByHost = new Map<string, Set<string>>();
  const hosted = new Set<string>();
  for (const { host_id, guest_id } of edges) {
    const guests = guestsByHost.get(host_id) ?? new Set<string>();
    guests.add(guest_id);
    guestsByHost.set(host_id, guests);
    hosted.add(guest_id);
  }

  const expanded = new Set<string>();
  function branch(resource: MapResource, parentKey = ''): HostingTree {
    const key = parentKey ? parentKey + '/' + resource.id : resource.id;
    // Keep shared guests visible under both hosts, without following a cycle.
    if (expanded.has(resource.id)) return { key, resource, guests: [] };
    expanded.add(resource.id);
    const guests = [...(guestsByHost.get(resource.id) ?? [])].flatMap(id => {
      const guest = byId.get(id);
      return guest ? [branch(guest, key)] : [];
    });
    return { key, resource, guests };
  }

  const roots = resources.filter(resource => !hosted.has(resource.id)).map(resource => branch(resource));
  for (const resource of resources) {
    if (!expanded.has(resource.id)) roots.push(branch(resource));
  }
  return roots;
}

function pathTo(tree: HostingTree, id: string): string[] {
  if (tree.resource.id === id) return [tree.key];
  for (const guest of tree.guests) {
    const path = pathTo(guest, id);
    if (path.length) return [tree.key, ...path];
  }
  return [];
}

function TreeBranch({ tree, open, onToggle, selectedId, onSelect, hosted = false }: {
  tree: HostingTree;
  open: (key: string) => boolean;
  onToggle: (key: string) => void;
  selectedId: string;
  onSelect: (id: string) => void;
  hosted?: boolean;
}) {
  const groupId = useId();
  const expanded = open(tree.key);
  const { resource, guests } = tree;
  return <li>
    <div className="inventory-tree-row">
      {guests.length > 0
        ? <button className="inventory-tree-toggle" type="button" aria-expanded={expanded} aria-controls={groupId}
            aria-label={`${expanded ? 'Recolher' : 'Expandir'} ${resource.display_name}`}
            onClick={() => onToggle(tree.key)}><span aria-hidden="true">{expanded ? '▾' : '▸'}</span></button>
        : <span aria-hidden="true" />}
      <button className="inventory-map-node" type="button" aria-pressed={selectedId === resource.id}
        onClick={() => onSelect(resource.id)}>
        <strong>{resource.display_name}</strong>
        <span>{hosted && 'Alojado · '}{resourceTypeLabel(resource.resource_type)}</span>
      </button>
    </div>
    {guests.length > 0 && <ul id={groupId} className="inventory-tree-children"
      aria-label={`Recursos alojados por ${resource.display_name}`} hidden={!expanded}>
      {expanded && guests.map(guest => <TreeBranch key={guest.key} tree={guest}
        open={open} onToggle={onToggle} selectedId={selectedId} onSelect={onSelect} hosted />)}
    </ul>}
  </li>;
}

function HostingTreeMap({ focused }: { focused?: MapResource }) {
  const { result, retry } = useRemote(getHostingMap);
  const [selectedId, select] = useState(focused?.id);
  const [overrides, setOverrides] = useState<Record<string, boolean>>({});
  const initialOpen = new Set<string>();
  let trees: HostingTree[] = [];
  if (result.status === 'success') {
    const overview = hostingTrees(result.data);
    if (focused) {
      for (const tree of overview) {
        const path = pathTo(tree, focused.id);
        if (!path.length) continue;
        trees.push(tree);
        path.forEach(key => initialOpen.add(key));
      }
    } else {
      trees = overview;
      trees.forEach(tree => initialOpen.add(tree.key));
    }
  }
  const isolated = focused && !trees.length;
  if (isolated) trees = [{ key: focused.id, resource: focused, guests: [] }];

  const data = result.status === 'success' ? result.data : null;
  const selected = data?.resources.find(resource => resource.id === selectedId) ?? focused ?? trees[0]?.resource;
  if (!selected) {
    if (result.status === 'loading') return <Loading label="A carregar as relações…" />;
    if (result.status === 'error') return <ErrorNotice message={errorMessage(result.error)} retry={retry} />;
    return <section className="surface detail-panel">
      <h2>Sem ramos de alojamento</h2>
      <p className="muted">Não existem relações de alojamento visíveis para esta conta.</p>
    </section>;
  }

  function open(key: string) {
    return overrides[key] ?? initialOpen.has(key);
  }

  return <div className="inventory-map-layout">
    <section className="surface detail-panel" aria-label="Relações de alojamento">
      {result.status === 'loading' && <Loading label="A carregar as relações…" />}
      {result.status === 'error' &&
        <ErrorNotice message="Não foi possível consultar o alojamento." retry={retry} />}
      <ul className="inventory-tree">
        {trees.map(tree => <TreeBranch key={tree.key} tree={tree} open={open}
          onToggle={key => setOverrides(current => ({ ...current, [key]: !open(key) }))}
          selectedId={selected.id} onSelect={select} />)}
      </ul>
      {isolated && result.status === 'success' && <p className="muted">Alojamento por confirmar</p>}
    </section>
    <MapDetail selected={selected} />
  </div>;
}

function MapDetail({ selected }: { selected: MapResource }) {
  const { session } = useSession();
  return <section className="surface detail-panel inventory-map-detail" aria-labelledby="map-selected">
    <h2 id="map-selected" aria-live="polite">{selected.display_name}</h2>
    <p className="muted">{resourceTypeLabel(selected.resource_type)}</p>
    <Link className="resource-link" to={resourceUrl(selected)}>Abrir ficha de {selected.display_name}</Link>
    {selected.resource_type === 'virtual_machine' &&
      <ResourceProxmoxSection key={'proxmox-' + selected.id} resourceId={selected.id} compact />}
    {session.user?.roles.includes('monitoring_reader') && <MapAvailability key={'checks-' + selected.id} resource={selected} />}
  </section>;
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

function MapAvailability({ resource }: { resource: MapResource }) {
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
