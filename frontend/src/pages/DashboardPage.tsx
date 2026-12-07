import { useEffect, useMemo, useRef, useState } from 'react';
import { supportsManualHosting } from '../api/contracts';
import { getInventoryMap, resourceImageUrl } from '../api/inventory';
import type { InventoryMapData, MapRelation, MapResource } from '../api/inventory';
import { useRemote } from '../api/useRemote';
import { useSession } from '../auth/SessionProvider';
import { AvailabilityIndicator, availabilityUnconfirmed, resourceAvailability } from '../components/AvailabilityIndicator';
import { ErrorNotice, Loading } from '../components/Feedback';
import { Icon } from '../components/Icon';
import { ResourceKind } from '../components/ResourceKind';
import { inventoryTrees, relationLabels, treeRelationships, useInventoryAvailability } from '../inventory/map';
import type { MapTree } from '../inventory/map';

type AppCard = MapResource & {
  link: string;
  placement?: { relation: MapRelation; parent: string };
};

function dashboardApps(data: InventoryMapData): AppCard[] {
  const placements = new Map<string, NonNullable<AppCard['placement']>>();
  function visit(branch: MapTree, parent?: string) {
    if (parent && branch.relation && !placements.has(branch.resource.id)) {
      placements.set(branch.resource.id, { parent, relation: branch.relation });
    }
    branch.children.forEach(child => visit(child, branch.resource.display_name));
  }

  inventoryTrees(treeRelationships(data)).forEach(branch => visit(branch));
  return data.resources.flatMap(resource => resource.link && supportsManualHosting(resource.resource_type)
    ? [{ ...resource, link: resource.link, placement: placements.get(resource.id) }]
    : []);
}

function readOrder(key: string): string[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(key) ?? 'null');
    return Array.isArray(value) ? value.filter((id): id is string => typeof id === 'string') : [];
  } catch {
    return [];
  }
}

function reconcileOrder(order: string[], ids: string[]): string[] {
  const eligible = new Set(ids);
  return [...new Set([...order.filter(id => eligible.has(id)), ...ids])];
}

export function DashboardPage() {
  const { session } = useSession();
  const user = session.user;
  const canRead = user?.roles.some(role => role === 'inventory_reader' || role === 'inventory_editor');
  return canRead && user ? <Dashboard key={user.id} userId={user.id} /> : <>
    <div className="page-heading"><h1>Dashboard</h1></div>
    <ErrorNotice message="You do not have permission to view Inventory." />
  </>;
}

function Dashboard({ userId }: { userId: string }) {
  const { result, retry } = useRemote(getInventoryMap);
  if (result.status === 'success') return <AppGrid data={result.data} userId={userId} />;
  return <>
    <div className="page-heading"><h1>Dashboard</h1></div>
    {result.status === 'loading' ? <Loading label="Loading apps…" /> :
      <ErrorNotice message="Could not load apps." retry={retry} />}
  </>;
}

function AppGrid({ data, userId }: { data: InventoryMapData; userId: string }) {
  const availability = useInventoryAvailability();
  const cards = useMemo(() => new Map(dashboardApps(data).map(card => [card.id, card])), [data]);
  const ids = useMemo(() => [...cards.keys()], [cards]);
  const storageKey = 'livenet.dashboard.order.v1.' + userId;
  const [savedOrder, setSavedOrder] = useState(() => readOrder(storageKey));
  const [draft, setDraft] = useState<string[] | null>(null);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState(false);
  const dragged = useRef<string | null>(null);
  const [dropTarget, setDropTarget] = useState<string | null>(null);
  const orderedIds = reconcileOrder(draft ?? savedOrder, ids);
  const editing = draft !== null;

  useEffect(() => {
    const next = reconcileOrder(savedOrder, ids);
    if (next.length === savedOrder.length && next.every((id, index) => id === savedOrder[index])) return;
    try {
      localStorage.setItem(storageKey, JSON.stringify(next));
    } catch {
      // The list remains usable when browser storage is disabled.
    }
    setSavedOrder(next);
  }, [ids, savedOrder, storageKey]);

  function move(id: string, destination: number) {
    const index = orderedIds.indexOf(id);
    if (!editing || index < 0 || destination < 0 || destination >= orderedIds.length || index === destination) return;
    const next = [...orderedIds];
    next.splice(index, 1);
    next.splice(destination, 0, id);
    setDraft(next);
    setNotice(`${cards.get(id)?.display_name} moved to position ${destination + 1} of ${next.length}.`);
  }

  function cancel() {
    setDraft(null);
    setNotice('');
    setError(false);
    dragged.current = null;
    setDropTarget(null);
  }

  function save() {
    try {
      localStorage.setItem(storageKey, JSON.stringify(orderedIds));
    } catch {
      setError(true);
      return;
    }
    setSavedOrder(orderedIds);
    cancel();
    setNotice('Layout saved.');
  }

  return <>
    <div className="page-heading">
      <h1>Dashboard</h1>
      {ids.length > 1 && <div className="page-actions">
        {editing ? <>
          <button type="button" className="button" onClick={save}><Icon name="save" /> Save</button>
          <button type="button" className="button button-secondary" onClick={cancel}><Icon name="cancel" /> Cancel</button>
        </> : <button type="button" className="button button-secondary" onClick={() => {
          setNotice('');
          setDraft(orderedIds);
        }}><Icon name="edit" /> Edit layout</button>}
      </div>}
    </div>
    {editing && <p className="muted">Drag cards or use the move buttons to change their order.</p>}
    {error && <ErrorNotice message="Could not save the layout in this browser." />}
    <p className="sr-only" role="status">{notice}</p>
    {!ids.length && <section className="surface empty-state"><h2>No apps to launch</h2></section>}
    <ul className="dashboard-grid" aria-label="Apps">
      {orderedIds.map((id, index) => {
        const card = cards.get(id)!;
        const contents = <>
          <div className="dashboard-card-art">
            {card.has_image ? <img src={resourceImageUrl(id)} alt="" loading="lazy" /> :
              <span className="dashboard-card-placeholder"><Icon name={card.resource_type === 'container' ? 'inventory' : 'dashboard'} /></span>}
            {!editing && <span className="dashboard-card-external"><Icon name="external" /></span>}
          </div>
          <div className="dashboard-card-content">
            <h2 id={`app-${id}-name`}>{card.display_name}</h2>
            <div className="dashboard-card-details" id={`app-${id}-details`}>
              {card.placement && <p className="dashboard-card-relation">
                {relationLabels[card.placement.relation]} · {card.placement.parent}
              </p>}
              <div className="dashboard-card-meta">
                <ResourceKind value={card.resource_type} />
                <AvailabilityIndicator status={availability ? resourceAvailability(availability.get(id)) : availabilityUnconfirmed} />
              </div>
            </div>
          </div>
        </>;
        return editing ? <li key={id} className="dashboard-card dashboard-card-editing" draggable
          data-drop-target={dropTarget === id || undefined}
          onDragStart={event => {
            dragged.current = id;
            event.dataTransfer.effectAllowed = 'move';
            event.dataTransfer.setData('text/plain', id);
          }}
          onDragOver={event => {
            if (dragged.current && dragged.current !== id) {
              event.preventDefault();
              event.dataTransfer.dropEffect = 'move';
              setDropTarget(id);
            }
          }}
          onDrop={event => {
            event.preventDefault();
            if (dragged.current) move(dragged.current, index);
            dragged.current = null;
            setDropTarget(null);
          }}
          onDragEnd={() => {
            dragged.current = null;
            setDropTarget(null);
          }}>
          {contents}
          <div className="dashboard-card-controls">
            <button type="button" className="button button-secondary button-small"
              aria-label={`Move ${card.display_name} earlier`} disabled={index === 0}
              onClick={() => move(id, index - 1)}><Icon name="previous" /> Earlier</button>
            <button type="button" className="button button-secondary button-small"
              aria-label={`Move ${card.display_name} later`} disabled={index === orderedIds.length - 1}
              onClick={() => move(id, index + 1)}>Later <Icon name="next" /></button>
          </div>
        </li> : <li key={id}>
          <a className="dashboard-card dashboard-app-link" href={card.link} target="_blank" rel="noopener noreferrer"
            aria-labelledby={`app-${id}-name app-${id}-new-tab`} aria-describedby={`app-${id}-details`}>
            {contents}
            <span className="sr-only" id={`app-${id}-new-tab`}>(opens in a new tab)</span>
          </a>
        </li>;
      })}
    </ul>
  </>;
}
