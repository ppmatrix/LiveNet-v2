import { useCallback } from 'react';
import { supportsManualHosting } from '../api/contracts';
import type { InventoryMapData, MapEdge, MapRelation, MapResource } from '../api/inventory';
import { getResourceAvailability, MONITORING_REFRESH_MS } from '../api/monitoring';
import { useRemote } from '../api/useRemote';
import { useSession } from '../auth/SessionProvider';

export const relationLabels: Record<MapRelation, string> = {
  connected_to: 'Connected to network',
  member_of: 'Cluster member',
  hosts: 'Hosted',
};

export interface MapTree {
  key: string;
  resource: MapResource;
  relation?: MapRelation;
  children: MapTree[];
}

export function treeRelationships(data: InventoryMapData): InventoryMapData {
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

export function inventoryTrees({ resources, edges }: InventoryMapData): MapTree[] {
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


export function useInventoryAvailability() {
  const { session } = useSession();
  const canMonitor = session.user?.roles.includes('monitoring_reader') ?? false;
  const load = useCallback((signal: AbortSignal) =>
    canMonitor ? getResourceAvailability(signal) : Promise.resolve(null), [canMonitor]);
  const { result } = useRemote(load, canMonitor ? MONITORING_REFRESH_MS : undefined);
  return canMonitor && result.status === 'success' ? result.data : null;
}
