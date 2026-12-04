import { AvailabilityIndicator, availabilityUnconfirmed, checkAvailability, noChecks, resourceAvailability } from '../components/AvailabilityIndicator';
import { ResourceKind } from '../components/ResourceKind';
import { useCallback, useId, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { ApiError, errorMessage } from '../api/client';
import type { Resource } from '../api/contracts';
import { getInventoryMap, getResource, type InventoryMapData, type MapEdge, type MapRelation, type MapResource } from '../api/inventory';
import { getChecks, getResourceAvailability, type ResourceAvailability } from '../api/monitoring';
import { useRemote } from '../api/useRemote';
import { useSession } from '../auth/SessionProvider';
import { ErrorNotice, Loading } from '../components/Feedback';
import { ResourceProxmoxSection } from '../components/ResourceProxmoxSection';
import { ResourceSshActions } from '../components/ResourceSshActions';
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
      <p className="muted">Rede, pertença ao cluster e alojamento dos recursos.</p></div>
      {canRead && resourceId && <div className="page-actions">
        <Link className="button button-secondary" to="/inventory/map">Ver mapa completo</Link>
      </div>}
    </div>
    {!canRead && <ErrorNotice message="Sem permissão para consultar o Inventário." />}
    {canRead && (resourceId ? <FocusedMap key={resourceId} resourceId={resourceId} /> : <InventoryTreeMap />)}
  </>;
}

function FocusedMap({ resourceId }: { resourceId: string }) {
  const load = useCallback((signal: AbortSignal) => getResource(resourceId, signal), [resourceId]);
  const { result, retry } = useRemote(load);
  if (result.status === 'loading') return <Loading label="A carregar o recurso…" />;
  if (result.status === 'error') return <ErrorNotice message={errorMessage(result.error)} retry={retry} />;
  return <InventoryTreeMap key={result.data.id} focused={result.data} />;
}

const relationLabels: Record<MapRelation, string> = {
  connected_to: 'Ligado à rede',
  member_of: 'Membro do cluster',
  hosts: 'Alojado',
};

interface MapTree {
  key: string;
  resource: MapResource;
  relation?: MapRelation;
  children: MapTree[];
}

function inventoryTrees({ resources, edges }: InventoryMapData): MapTree[] {
  const byId = new Map(resources.map(resource => [resource.id, resource]));
  const childEdges = new Map<string, MapEdge[]>();
  const parents = new Set<string>();
  const children = new Set<string>();
  for (const edge of edges) {
    const siblings = childEdges.get(edge.parent_id) ?? [];
    siblings.push(edge);
    childEdges.set(edge.parent_id, siblings);
    parents.add(edge.parent_id);
    children.add(edge.child_id);
  }

  const expanded = new Set<string>();
  function branch(resource: MapResource, parentKey = '', relation?: MapRelation): MapTree {
    const key = parentKey ? `${parentKey}/${relation}/${resource.id}` : resource.id;
    // Render links shared across branches while expanding each resource only once.
    if (expanded.has(resource.id)) return { key, resource, relation, children: [] };
    expanded.add(resource.id);
    const descendants = (childEdges.get(resource.id) ?? []).flatMap(edge => {
      const child = byId.get(edge.child_id);
      return child ? [branch(child, key, edge.relation_type)] : [];
    });
    return { key, resource, relation, children: descendants };
  }

  const rootResources = resources.filter(resource => parents.has(resource.id) && !children.has(resource.id));
  rootResources.sort((left, right) => Number(right.resource_type === 'network') - Number(left.resource_type === 'network')
    || left.display_name.localeCompare(right.display_name, 'pt-PT'));
  const roots = rootResources.map(resource => branch(resource));
  for (const resource of resources) {
    if (parents.has(resource.id) && !expanded.has(resource.id)) roots.push(branch(resource));
  }
  return roots;
}

function pathTo(tree: MapTree, id: string): string[] {
  if (tree.resource.id === id) return [tree.key];
  for (const guest of tree.children) {
    const path = pathTo(guest, id);
    if (path.length) return [tree.key, ...path];
  }
  return [];
}

function TreeBranch({ tree, open, onToggle, selectedId, onSelect, availability }: {
  tree: MapTree;
  open: (key: string) => boolean;
  onToggle: (key: string) => void;
  selectedId: string;
  onSelect: (id: string) => void;
  availability: ReadonlyMap<string, ResourceAvailability> | null;
}) {
  const groupId = useId();
  const expanded = open(tree.key);
  const { resource, relation, children } = tree;
  return <li>
    <div className="inventory-tree-row">
      {children.length > 0
        ? <button className="inventory-tree-toggle" type="button" aria-expanded={expanded} aria-controls={groupId}
            aria-label={`${expanded ? 'Recolher' : 'Expandir'} ${resource.display_name}`}
            onClick={() => onToggle(tree.key)}><span aria-hidden="true">{expanded ? '▾' : '▸'}</span></button>
        : <span aria-hidden="true" />}
      <button className="inventory-map-node" type="button" aria-pressed={selectedId === resource.id}
        aria-labelledby={groupId + '-name'} aria-describedby={groupId + '-meta'}
        onClick={() => onSelect(resource.id)}>
        <strong id={groupId + '-name'}>{resource.display_name}</strong>
        <span className="inventory-tree-meta" id={groupId + '-meta'}>
          {relation && <span className="inventory-tree-relation" data-relation={relation}>{relationLabels[relation]}</span>}
          {' '}<ResourceKind value={resource.resource_type} />
          {' '}<AvailabilityIndicator status={availability ? resourceAvailability(availability.get(resource.id))
            : availabilityUnconfirmed} />
        </span>
      </button>
    </div>
    {children.length > 0 && <ul id={groupId} className="inventory-tree-children"
      aria-label={`Relações de ${resource.display_name}`} hidden={!expanded}>
      {expanded && children.map(child => <TreeBranch key={child.key} tree={child}
        open={open} onToggle={onToggle} selectedId={selectedId} onSelect={onSelect} availability={availability} />)}
    </ul>}
  </li>;
}

function InventoryTreeMap({ focused }: { focused?: Resource }) {
  const { result, retry } = useRemote(getInventoryMap);
  const { session } = useSession();
  const canMonitor = session.user?.roles.includes('monitoring_reader') ?? false;
  const loadAvailability = useCallback((signal: AbortSignal) =>
    canMonitor ? getResourceAvailability(signal) : Promise.resolve(null), [canMonitor]);
  const { result: monitoring } = useRemote(loadAvailability, canMonitor ? 15000 : undefined);
  const availability = canMonitor && monitoring.status === 'success' ? monitoring.data : null;
  const [selectedId, select] = useState(focused?.id);
  const [overrides, setOverrides] = useState<Record<string, boolean>>({});
  const initialOpen = new Set<string>();
  const data = result.status === 'success' ? result.data : null;
  let trees: MapTree[] = [];
  let unlinked: MapResource[] = [];
  if (data) {
    const overview = inventoryTrees(data);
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
      const linked = new Set(data.edges.flatMap(edge => [edge.parent_id, edge.child_id]));
      unlinked = data.resources.filter(resource => !linked.has(resource.id));
    }
  }
  const isolated = focused && !trees.length;
  if (isolated) trees = [{ key: focused.id, resource: focused, children: [] }];

  const selected = data?.resources.find(resource => resource.id === selectedId)
    ?? focused ?? trees[0]?.resource ?? unlinked[0];
  if (!selected) {
    if (result.status === 'loading') return <Loading label="A carregar as relações…" />;
    if (result.status === 'error') return <ErrorNotice message={errorMessage(result.error)} retry={retry} />;
    return <section className="surface detail-panel">
      <h2>Sem recursos no mapa</h2>
      <p className="muted">Não existem recursos visíveis para esta conta.</p>
    </section>;
  }

  function open(key: string) {
    return overrides[key] ?? initialOpen.has(key);
  }

  function renderBranch(tree: MapTree) {
    return <TreeBranch key={tree.key} tree={tree} open={open}
      onToggle={key => setOverrides(current => ({ ...current, [key]: !open(key) }))}
      selectedId={selected?.id ?? ''} onSelect={select} availability={availability} />;
  }

  return <div className="inventory-map-layout">
    <section className="surface detail-panel" aria-label="Relações do Inventário">
      {result.status === 'loading' && <Loading label="A carregar as relações…" />}
      {result.status === 'error' &&
        <ErrorNotice message="Não foi possível consultar as relações." retry={retry} />}
      {trees.length > 0 && <ul className="inventory-tree">{trees.map(renderBranch)}</ul>}
      {isolated && result.status === 'success' && <p className="muted">Sem relações no mapa.</p>}
      {unlinked.length > 0 && <details className="inventory-tree-unlinked" open={!trees.length}>
        <summary>Recursos sem relações no mapa</summary>
        <ul className="inventory-tree">
          {unlinked.map(resource => renderBranch({ key: resource.id, resource, children: [] }))}
        </ul>
      </details>}
    </section>
    <MapDetail selected={selected} resource={focused?.id === selected.id ? focused : undefined} />
  </div>;
}

function MapDetail({ selected, resource }: { selected: MapResource; resource?: Resource }) {
  const { session } = useSession();
  return <section className="surface detail-panel inventory-map-detail" aria-labelledby="map-selected">
    <h2 id="map-selected" aria-live="polite">{selected.display_name}</h2>
    <p><ResourceKind value={selected.resource_type} /></p>
    <Link className="resource-link" to={resourceUrl(selected)}>Abrir ficha de {selected.display_name}</Link>
    <MapSshActions key={selected.id} resourceId={selected.id} resource={resource} />
    {selected.resource_type === 'virtual_machine' &&
      <ResourceProxmoxSection key={'proxmox-' + selected.id} resourceId={selected.id} compact />}
    {session.user?.roles.includes('monitoring_reader') && <MapAvailability key={'checks-' + selected.id} resource={selected} />}
  </section>;
}

function MapSshActions({ resourceId, resource }: { resourceId: string; resource?: Resource }) {
  const load = useCallback((signal: AbortSignal) =>
    resource ? Promise.resolve(resource) : getResource(resourceId, signal), [resourceId, resource]);
  const { result } = useRemote(load);
  if (result.status !== 'success' || result.data.id !== resourceId || !result.data.ssh_alias) return null;
  return <div className="inventory-map-ssh">
    <h3>SSH</h3>
    <ResourceSshActions alias={result.data.ssh_alias} />
  </div>;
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
  const { result, retry } = useRemote(load, 15000);
  if (result.status === 'error' && result.error instanceof ApiError && result.error.status === 403) return null;
  const data = result.status === 'success' ? result.data : null;
  return <div className="inventory-map-availability">
    <h3>Disponibilidade</h3>
    {result.status === 'loading' && <Loading label="A carregar os checks…" />}
    {result.status === 'error' && <ErrorNotice message={errorMessage(result.error)} retry={retry} />}
    {data && (data.items.length ? <ul>
      {data.items.map(check => {
        const status = checkAvailability(check);
        const completedAt = check.last_result?.completed_at;
        return <li key={check.id}>
          <div className="inventory-map-check"><strong>TCP {check.ipv4}:{check.port}</strong>
            <AvailabilityIndicator status={status} /></div>
          <dl>{status.tone === 'neutral' && check.confirmed_state !== 'unknown' &&
            <div><dt>Estado confirmado</dt><dd>{check.confirmed_state === 'up' ? 'Disponível' : 'Indisponível'}</dd></div>}
            <div><dt>Frescura</dt><dd>{freshnessLabels[check.freshness]}</dd></div>
            <div><dt>Último resultado</dt><dd>{typeof completedAt === 'string'
              ? <time dateTime={completedAt}>{formatDate(completedAt)}</time> : 'Sem resultados'}</dd></div></dl>
        </li>;
      })}
    </ul> : <p><AvailabilityIndicator status={noChecks} /></p>)}
    {data && data.total > data.per_page && <div className="inventory-map-pages">
      <button className="button button-secondary button-small" disabled={page === 1} onClick={() => setPage(page - 1)}>Anterior</button>
      <button className="button button-secondary button-small" disabled={page * data.per_page >= data.total}
        onClick={() => setPage(page + 1)}>Seguinte</button>
    </div>}
  </div>;
}
