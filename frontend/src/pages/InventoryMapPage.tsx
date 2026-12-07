import { Icon } from '../components/Icon';
import { AvailabilityIndicator, availabilityUnconfirmed, checkAvailability, freshnessLabels, noChecks, resourceAvailability } from '../components/AvailabilityIndicator';
import { ResourceKind } from '../components/ResourceKind';
import { useCallback, useId, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { ApiError, errorMessage, isRecord } from '../api/client';
import type { Resource } from '../api/contracts';
import { supportsManualHosting } from '../api/contracts';
import { getInventoryMap, getResource, resourceImageUrl, type InventoryMapData, type MapEdge, type MapRelation, type MapResource } from '../api/inventory';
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
    <div className="page-heading"><div><h1>Inventory Map</h1>
      <p className="muted">Resource networks, cluster membership, and hosting.</p></div>
      <div className="page-actions">
        <Link className="button button-secondary" to="/inventory"><Icon name="inventory" /> Inventory</Link>
        {canRead && resourceId && <Link className="button button-secondary" to="/inventory/map"><Icon name="map" /> View full map</Link>}
      </div>
    </div>
    {!canRead && <ErrorNotice message="You do not have permission to view Inventory." />}
    {canRead && (resourceId ? <FocusedMap key={resourceId} resourceId={resourceId} /> : <InventoryTreeMap />)}
  </>;
}

function FocusedMap({ resourceId }: { resourceId: string }) {
  const load = useCallback((signal: AbortSignal) => getResource(resourceId, signal), [resourceId]);
  const { result, retry } = useRemote(load);
  if (result.status === 'loading') return <Loading label="Loading resource…" />;
  if (result.status === 'error') return <ErrorNotice message={errorMessage(result.error)} retry={retry} />;
  return <InventoryTreeMap key={result.data.id} focused={result.data} />;
}

const relationLabels: Record<MapRelation, string> = {
  connected_to: 'Connected to network',
  member_of: 'Cluster member',
  hosts: 'Hosted',
};

interface MapTree {
  key: string;
  resource: MapResource;
  relation?: MapRelation;
  children: MapTree[];
}

function treeRelationships(data: InventoryMapData): InventoryMapData {
  const applications = new Set(data.resources.filter(resource => supportsManualHosting(resource.resource_type)).map(resource => resource.id));
  const applicationHosting = new Map<string, MapEdge>();
  for (const edge of data.edges) {
    if (edge.relation_type === 'hosts' && applications.has(edge.child_id) && !applicationHosting.has(edge.child_id)) {
      applicationHosting.set(edge.child_id, edge);
    }
  }
  return {
    resources: data.resources,
    edges: data.edges.filter(edge => !applicationHosting.has(edge.child_id) || applicationHosting.get(edge.child_id) === edge),
  };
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

  // Select the canonical occurrence by stable IDs before sorting for display.
  for (const siblings of childEdges.values()) {
    siblings.sort((left, right) => left.child_id.localeCompare(right.child_id)
      || left.relation_type.localeCompare(right.relation_type));
  }
  const stableResources = [...resources].sort((left, right) => left.id.localeCompare(right.id));
  const rootResources = stableResources.filter(resource => parents.has(resource.id) && !children.has(resource.id));
  rootResources.sort((left, right) => Number(right.resource_type === 'network') - Number(left.resource_type === 'network'));
  const roots = rootResources.map(resource => branch(resource));
  for (const resource of stableResources) {
    if (parents.has(resource.id) && !expanded.has(resource.id)) roots.push(branch(resource));
  }
  function sortBranches(branches: MapTree[]) {
    branches.sort((left, right) => Number(right.resource.resource_type === 'network') - Number(left.resource.resource_type === 'network')
      || left.resource.display_name.localeCompare(right.resource.display_name, 'en'));
    branches.forEach(({ children }) => sortBranches(children));
  }
  sortBranches(roots);
  return roots;
}

function pathTo(tree: MapTree, id: string): string[] {
  if (tree.resource.id === id) return [tree.resource.id];
  for (const guest of tree.children) {
    const path = pathTo(guest, id);
    if (path.length) return [tree.resource.id, ...path];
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
  const expanded = open(tree.resource.id);
  const { resource, relation, children } = tree;
  return <li>
    <div className="inventory-tree-row">
      {children.length > 0
        ? <button className="inventory-tree-toggle" type="button" aria-expanded={expanded} aria-controls={groupId}
            aria-label={`${expanded ? 'Collapse' : 'Expand'} ${resource.display_name}`}
            onClick={() => onToggle(resource.id)}><Icon name={expanded ? 'expand' : 'next'} /></button>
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
        {resource.has_image && <img className="inventory-tree-thumbnail" src={resourceImageUrl(resource.id)} alt="" loading="lazy" />}
      </button>
    </div>
    {children.length > 0 && <ul id={groupId} className="inventory-tree-children"
      aria-label={`Relationships for ${resource.display_name}`} hidden={!expanded}>
      {expanded && children.map(child => <TreeBranch key={child.key} tree={child}
        open={open} onToggle={onToggle} selectedId={selectedId} onSelect={onSelect} availability={availability} />)}
    </ul>}
  </li>;
}

const expansionKey = 'livenet.inventory.map.expansion.v1';
const unlinkedBranch = 'unlinked';

interface Expansion {
  defaultOpen: boolean | null;
  overrides: Record<string, boolean>;
}

function loadExpansion(): Expansion {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(expansionKey) ?? 'null');
    if (isRecord(value) && (value.defaultOpen === null || typeof value.defaultOpen === 'boolean') && isRecord(value.overrides)) {
      const overrides = Object.fromEntries(Object.entries(value.overrides)
        .filter((entry): entry is [string, boolean] => typeof entry[1] === 'boolean'));
      return { defaultOpen: value.defaultOpen, overrides };
    }
  } catch {
    // The map still works in browsers that block local storage.
  }
  return { defaultOpen: null, overrides: {} };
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
  const [expansion, setExpansion] = useState(loadExpansion);
  const initialOpen = new Set<string>();
  const data = result.status === 'success' ? result.data : null;
  let trees: MapTree[] = [];
  let unlinked: MapResource[] = [];
  if (data) {
    const relationships = treeRelationships(data);
    const overview = inventoryTrees(relationships);
    if (focused) {
      for (const tree of overview) {
        const path = pathTo(tree, focused.id);
        if (!path.length) continue;
        trees.push(tree);
        path.forEach(key => initialOpen.add(key));
      }
    } else {
      trees = overview;
      trees.forEach(tree => initialOpen.add(tree.resource.id));
      if (!trees.length) initialOpen.add(unlinkedBranch);
      const linked = new Set(relationships.edges.flatMap(edge => [edge.parent_id, edge.child_id]));
      unlinked = data.resources.filter(resource => !linked.has(resource.id));
    }
  }
  const isolated = focused && !trees.length;
  if (isolated) trees = [{ key: focused.id, resource: focused, children: [] }];

  const selected = data?.resources.find(resource => resource.id === selectedId)
    ?? focused ?? trees[0]?.resource ?? unlinked[0];
  if (!selected) {
    if (result.status === 'loading') return <Loading label="Loading relationships…" />;
    if (result.status === 'error') return <ErrorNotice message={errorMessage(result.error)} retry={retry} />;
    return <section className="surface detail-panel">
      <h2>No resources on the map</h2>
      <p className="muted">No resources are visible to this account.</p>
    </section>;
  }

  function open(key: string) {
    return expansion.overrides[key] ?? expansion.defaultOpen ?? initialOpen.has(key);
  }

  function saveExpansion(next: Expansion) {
    setExpansion(next);
    try {
      localStorage.setItem(expansionKey, JSON.stringify(next));
    } catch {
      // Keep using the in-memory state when storage is unavailable.
    }
  }

  function toggle(key: string) {
    saveExpansion({ ...expansion, overrides: { ...expansion.overrides, [key]: !open(key) } });
  }

  function renderBranch(tree: MapTree) {
    return <TreeBranch key={tree.key} tree={tree} open={open}
      onToggle={toggle}
      selectedId={selected?.id ?? ''} onSelect={select} availability={availability} />;
  }

  return <div className="inventory-map-layout">
    <section className="surface detail-panel" aria-label="Inventory relationships">
      {result.status === 'loading' && <Loading label="Loading relationships…" />}
      {result.status === 'error' &&
        <ErrorNotice message="Could not load relationships." retry={retry} />}
      {(trees.some(tree => tree.children.length > 0) || unlinked.length > 0) && <div className="inventory-map-controls">
        <button className="button button-secondary button-small" type="button" onClick={() => saveExpansion({ defaultOpen: true, overrides: {} })}><Icon name="expand" /> Expand all</button>
        <button className="button button-secondary button-small" type="button" onClick={() => saveExpansion({ defaultOpen: false, overrides: {} })}><Icon name="collapse" /> Collapse all</button>
      </div>}
      {trees.length > 0 && <ul className="inventory-tree">{trees.map(renderBranch)}</ul>}
      {isolated && result.status === 'success' && <p className="muted">No relationships on the map.</p>}
      {unlinked.length > 0 && <details className="inventory-tree-unlinked" open={open(unlinkedBranch)}>
        <summary onClick={event => { event.preventDefault(); toggle(unlinkedBranch); }}>Resources without relationships</summary>
        {open(unlinkedBranch) && <ul className="inventory-tree">
          {unlinked.map(resource => renderBranch({ key: resource.id, resource, children: [] }))}
        </ul>}
      </details>}
    </section>
    <MapDetail selected={selected} resource={focused?.id === selected.id ? focused : undefined} />
  </div>;
}

function MapDetail({ selected, resource }: { selected: MapResource; resource?: Resource }) {
  const { session } = useSession();
  return <section className="surface detail-panel inventory-map-detail" aria-labelledby="map-selected">
    <div className="resource-name-row inventory-map-heading">
      {selected.has_image && <img className="resource-name-image" src={resourceImageUrl(selected.id)} alt={`Image of ${selected.display_name}`} />}
      <h2 id="map-selected" aria-live="polite">{selected.display_name}</h2>
    </div>
    <p><ResourceKind value={selected.resource_type} /></p>
    <MapResourceActions key={selected.id} selected={selected} resource={resource} />
    {selected.resource_type === 'virtual_machine' &&
      <ResourceProxmoxSection key={'proxmox-' + selected.id} resourceId={selected.id} compact />}
    {session.user?.roles.includes('monitoring_reader') && <MapAvailability key={'checks-' + selected.id} resource={selected} />}
  </section>;
}

function MapResourceActions({ selected, resource }: { selected: MapResource; resource?: Resource }) {
  const resourceId = selected.id;
  const load = useCallback((signal: AbortSignal) =>
    resource ? Promise.resolve(resource) : getResource(resourceId, signal), [resourceId, resource]);
  const { result } = useRemote(load);
  const details = result.status === 'success' && result.data.id === resourceId ? result.data : undefined;
  return <>
    <div className="page-actions inventory-map-actions">
      <Link className="button" to={resourceUrl(selected)}><Icon name="details" /> View details</Link>
      {details?.link && <a className="button button-secondary" href={details.link} target="_blank" rel="noopener noreferrer">
        <Icon name="external" /> Open link
      </a>}
    </div>
    {details?.ssh_alias && <div className="inventory-map-ssh">
      <h3>SSH</h3>
      <ResourceSshActions alias={details.ssh_alias} />
    </div>}
  </>;
}

function MapAvailability({ resource }: { resource: MapResource }) {
  const [page, setPage] = useState(1);
  const load = useCallback((signal: AbortSignal) => getChecks(resource.id, page, signal), [resource.id, page]);
  const { result, retry } = useRemote(load, 15000);
  if (result.status === 'error' && result.error instanceof ApiError && result.error.status === 403) return null;
  const data = result.status === 'success' ? result.data : null;
  return <div className="inventory-map-availability">
    <h3>Availability</h3>
    {result.status === 'loading' && <Loading label="Loading checks…" />}
    {result.status === 'error' && <ErrorNotice message={errorMessage(result.error)} retry={retry} />}
    {data && (data.items.length ? <ul>
      {data.items.map(check => {
        const status = checkAvailability(check);
        const completedAt = check.last_result?.completed_at;
        return <li key={check.id}>
          <div className="inventory-map-check"><strong>TCP {check.ipv4}:{check.port}</strong>
            <AvailabilityIndicator status={status} /></div>
          <dl>{status.tone === 'neutral' && check.confirmed_state !== 'unknown' &&
            <div><dt>Confirmed status</dt><dd>{check.confirmed_state === 'up' ? 'Available' : 'Unavailable'}</dd></div>}
            <div><dt>Date freshness</dt><dd>{freshnessLabels[check.freshness]}</dd></div>
            <div><dt>Last result</dt><dd>{typeof completedAt === 'string'
              ? <time dateTime={completedAt}>{formatDate(completedAt)}</time> : 'No results'}</dd></div></dl>
        </li>;
      })}
    </ul> : <p><AvailabilityIndicator status={noChecks} /></p>)}
    {data && data.total > data.per_page && <div className="inventory-map-pages">
      <button className="button button-secondary button-small" disabled={page === 1} onClick={() => setPage(page - 1)}><Icon name="previous" /> Previous</button>
      <button className="button button-secondary button-small" disabled={page * data.per_page >= data.total}
        onClick={() => setPage(page + 1)}><Icon name="next" /> Next</button>
    </div>}
  </div>;
}
