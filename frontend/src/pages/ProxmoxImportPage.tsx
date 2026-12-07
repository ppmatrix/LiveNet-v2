import { Icon } from '../components/Icon';
import { useState } from 'react';
import { Link } from 'react-router';
import { ApiError, errorMessage } from '../api/client';
import {
  approveProxmoxCandidates, getInventoryMap, listProxmoxCandidates,
  type MapResource, type ProxmoxCandidate, type ProxmoxDecision, type ProxmoxApproval, type ProxmoxTopologyResult,
} from '../api/inventory';
import { useRemote } from '../api/useRemote';
import { useSession } from '../auth/SessionProvider';
import { ErrorNotice, Loading } from '../components/Feedback';

const reasons: Record<string, string> = {
  candidate_changed: 'The candidate changed or became inaccessible. Refresh the list.',
  hosting_conflict: 'A hosting relationship conflicts with this selection. Review hosting in Inventory.',
  association_required: 'A resource with this name already exists. Confirm the link to the existing resource.',
  identity_conflict: 'Identity associations conflict. Review the configuration.',
  resource_not_editable: 'A linked resource is unavailable for editing.',
  topology_changed: 'The topology or selected guests have changed. Refresh the candidates.',
  member_of_conflict: 'A membership conflicts with this selection.',
  connected_to_conflict: 'The cluster has a network link that conflicts with this selection.',
  relation_scheduled: 'An equivalent relationship is already scheduled.',
  network_not_editable: 'The selected network is unavailable for linking.',
};

function message(error: unknown) {
  if (error instanceof ApiError) {
    if (error.code === 'proxmox_not_configured') return 'Proxmox import needs configuration.';
    if (error.code === 'proxmox_unavailable') return 'Could not reach Proxmox.';
  }
  return errorMessage(error);
}

function Association({ label, options, value, onChange, automatic }: {
  label: string; options: MapResource[]; value: string; onChange: (id: string) => void; automatic: string;
}) {
  return <label>{label}
    <select value={value} onChange={event => onChange(event.target.value)}>
      <option value="">{automatic}</option>
      {options.map(resource => <option key={resource.id} value={resource.id}>
        {resource.display_name} ({resource.id})
      </option>)}
    </select>
  </label>;
}

function topologyMessage(result: Extract<ProxmoxTopologyResult, { state: 'review' }>) {
  const detail = [
    result.subject && `Resource: ${result.subject}.`,
    result.expected && `Expected target: ${result.expected}.`,
    result.current_source && result.current_target && `Recorded relationship: ${result.current_source} → ${result.current_target}.`,
    result.valid_from && `Valid from ${new Date(result.valid_from).toLocaleString('en-GB')}.`,
  ].filter(Boolean);
  return [reasons[result.reason] ?? 'Review required.', ...detail].join(' ');
}

export function ProxmoxImportPage() {
  const { session, expire } = useSession();
  const canApprove = session.user?.roles.includes('inventory_editor');
  const { result, retry } = useRemote(listProxmoxCandidates);
  const { result: inventory, retry: refreshInventory } = useRemote(getInventoryMap);
  const [clusterId, setClusterId] = useState('');
  const [networkId, setNetworkId] = useState('');
  const [nodeIds, setNodeIds] = useState<Record<string, string>>({});
  const [topologyResult, setTopologyResult] = useState<ProxmoxTopologyResult>();
  const [filter, setFilter] = useState('all');
  const [nodeFilter, setNodeFilter] = useState('');
  const [decisions, setDecisions] = useState<Record<number, string>>({});
  const [reviewedHosts, setReviewedHosts] = useState<Record<number, boolean>>({});
  const [selected, setSelected] = useState<number[]>([]);
  const [answers, setAnswers] = useState<ProxmoxApproval[]>([]);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string>();
  const candidates = result.status === 'success' ? result.data : undefined;
  const items = candidates?.items ?? [];
  const resources = inventory.status === 'success' ? inventory.data.resources : [];
  const choices = (type: string) => resources.filter(resource => resource.resource_type === type);
  const topology = candidates?.topology;
  const shown = items.filter(item => (filter === 'all' || filter === item.kind) && (!nodeFilter || nodeFilter === item.node));
  const selection = items.filter(item => selected.includes(item.vmid));

  function reviewed(item: ProxmoxCandidate) {
    const registered = item.binding?.mode === 'registered' ? item.binding.resource_id : undefined;
    const saved = answers.find(row => row.vmid === item.vmid && row.state === 'approved');
    const bound = saved?.state === 'approved' ? saved.resource_id : registered;
    const choice = decisions[item.vmid];
    const target = bound ?? (choice === 'create' ? undefined : choice);
    const hosts = target && inventory.status === 'success'
      ? inventory.data.edges.filter(edge => edge.relation_type === 'hosts' && edge.child_id === target)
        .map(edge => edge.parent_id) : [];
    const replace = reviewedHosts[item.vmid] && hosts.length ? { replace_host_ids: hosts } : {};
    const decision: ProxmoxDecision | null = bound ? { mode: 'reuse', resource_id: bound, ...replace }
      : target ? { mode: 'associate', resource_id: target, ...replace }
      : choice === 'create' ? { mode: 'create' } : null;
    return { bound, choice, hosts, decision };
  }

  const pendingReview = selection.some(item => !reviewed(item).decision);

  async function approve() {
    if (!topology?.nodes.length || pendingReview) return;
    setPending(true);
    setError(undefined);
    try {
      const approved = await approveProxmoxCandidates(selection.map(item => ({
        vmid: item.vmid, name: item.name, node: item.node, kind: item.kind, decision: reviewed(item).decision!,
      })), {
        ...topology, node_resource_ids: Object.fromEntries(
          Object.entries(nodeIds).filter(([node, id]) => id && topology.nodes.includes(node)),
        ),
        ...(clusterId ? { cluster_resource_id: clusterId } : {}),
        ...(networkId ? { network_resource_id: networkId } : {}),
      });
      setAnswers(previous => [
        ...previous.filter(row => !approved.items.some(item => item.vmid === row.vmid)), ...approved.items,
      ]);
      setTopologyResult(approved.topology);
      if (approved.topology.state === 'approved') {
        setSelected([]);
        setReviewedHosts({});
        refreshInventory();
      }
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 401) expire();
      else setError(message(failure));
    } finally {
      setPending(false);
    }
  }

  return <>
    <Link className="back-link" to="/inventory"><Icon name="back" /> Back to Inventory</Link>
    <div className="page-heading"><div><h1>Import from Proxmox</h1>
      <p className="muted">Review the topology, VMs, and containers to add or link to Inventory.</p></div></div>
    <section className="surface detail-panel">
      <div className="page-actions">
        <button type="button" className="button button-secondary" disabled={pending || result.status === 'loading'}
          onClick={() => {
            setSelected([]); setAnswers([]); setDecisions({}); setReviewedHosts({});
            setError(undefined); setTopologyResult(undefined);
            retry(); refreshInventory();
          }}><Icon name="refresh" /> Refresh candidates</button>
        {canApprove && <button type="button" className="button"
          disabled={pending || pendingReview || !topology?.nodes.length || inventory.status !== 'success'}
          onClick={() => void approve()}><Icon name="confirm" /> {pending ? 'Approving…' : selection.length
            ? `Approve topology and entries (${selection.length})` : 'Approve topology'}</button>}
      </div>
      {result.status === 'loading' && <Loading label="Loading Proxmox data…" />}
      {result.status === 'error' && <ErrorNotice message={message(result.error)} />}
      {error && <ErrorNotice message={error} />}
      {canApprove && inventory.status === 'error' && <ErrorNotice message="Could not load Inventory resources." />}
      {topologyResult?.state === 'review' && <ErrorNotice message={topologyMessage(topologyResult)} />}
      {topologyResult?.state === 'approved' &&
        <p role="status">Topology approved. <Link to={'/inventory/map?resource='
          + encodeURIComponent(topologyResult.resource_id)}><Icon name="map" /> View cluster on map</Link></p>}
      {topology && <>
        <h2>Cluster topology {topology.cluster_id}</h2>
        <p>{topology.nodes.length ? topology.nodes.join(', ') : 'Proxmox returned no confirmed nodes.'}</p>
        {canApprove && topology.nodes.length > 0 && inventory.status === 'success' &&
          <fieldset disabled={pending}>
            <legend>Inventory links</legend>
            <p className="muted">Choose the matching resource if you already created it manually.</p>
            <Association label="Cluster resource" options={choices('cluster')} value={clusterId}
              onChange={setClusterId} automatic="Match by identity or create" />
            {topology.nodes.map(node => <Association key={node} label={`Resource for ${node}`}
              options={choices('physical_host')} value={nodeIds[node] ?? ''}
              onChange={id => setNodeIds(current => ({ ...current, [node]: id }))}
              automatic="Match by identity or create" />)}
            <Association label="Cluster network" options={choices('network')} value={networkId}
              onChange={setNetworkId} automatic="Keep the existing link if present" />
          </fieldset>}
      </>}
      {candidates && <>
        <h2>VMs and containers</h2>
        <p>Proxmox returns guests visible to the token. Check its permissions to confirm guest coverage.</p>
        {candidates.visibility.known_missing > 0 && <p role="status">
          Known links missing from the Proxmox response: {candidates.visibility.known_missing}.
          Previously confirmed hosting links are preserved.
        </p>}
        {candidates.visibility.templates_excluded > 0 && <p>Templates excluded by LiveNet: {candidates.visibility.templates_excluded}.</p>}
        <div className="page-actions">
          <label>Guest type
            <select value={filter} disabled={pending} onChange={event => { setFilter(event.target.value); setSelected([]); }}>
              <option value="all">All</option><option value="qemu">QEMU VMs</option><option value="lxc">LXC containers</option>
            </select>
          </label>
          <label>Proxmox node
            <select value={nodeFilter} disabled={pending} onChange={event => { setNodeFilter(event.target.value); setSelected([]); }}>
              <option value="">All nodes</option>{topology?.nodes.map(node => <option key={node}>{node}</option>)}
            </select>
          </label>
        </div>
        <p>{shown.length} of {items.length} guests returned. Filters apply to this view.</p>
      </>}
      {candidates && !items.length && <p>The token has access to no VMs or containers.</p>}
      {pendingReview && <p>Confirm whether to link or create each selected entry.</p>}
      {shown.length > 0 && <div className="table-scroll"><table>
        <caption className="sr-only">Proxmox candidates</caption>
        <thead><tr>{canApprove && <th scope="col">Select</th>}<th scope="col">Name</th>
          <th scope="col">VMID</th><th scope="col">Type</th><th scope="col">Node</th>
          {canApprove && <th scope="col">Inventory resource</th>}<th scope="col">Result</th></tr></thead>
        <tbody>{shown.map(item => {
          const checked = selected.includes(item.vmid);
          const answer = answers.find(row => row.vmid === item.vmid);
          const { bound, choice, hosts } = reviewed(item);
          const configured = item.binding?.mode === 'configured' ? item.binding.resource_id : undefined;
          const possible = choices(item.kind === 'qemu' ? 'virtual_machine' : 'container')
            .filter(resource => !configured || resource.id === configured);
          const nameMatches = possible.filter(resource => resource.display_name.toLowerCase() === item.name.toLowerCase());
          const label = item.kind === 'qemu' ? 'VM' : 'CT';
          return <tr key={item.vmid}>
            {canApprove && <td><input type="checkbox" className="proxmox-candidate-select"
              aria-label={`Select ${label} ${item.vmid}`} checked={checked}
              disabled={pending || (!checked && selection.length >= 20)}
              onChange={() => setSelected(value => checked ? value.filter(id => id !== item.vmid) : [...value, item.vmid])} /></td>}
            <td>{item.name}</td><td>{item.vmid}</td><td>{item.kind === 'qemu' ? 'QEMU VM' : 'LXC container'}</td><td>{item.node}</td>
            {canApprove && <td>
              {bound ? <Link to={'/inventory/' + encodeURIComponent(bound)}>
                <Icon name="details" /> {resources.find(resource => resource.id === bound)?.display_name ?? 'Linked resource'}
              </Link> : <label>
                <select aria-label={`Resource for ${label} ${item.vmid}`} value={choice ?? ''} disabled={pending} onChange={event => {
                  const value = event.target.value;
                  setDecisions(current => ({ ...current, [item.vmid]: value }));
                  setReviewedHosts(current => ({ ...current, [item.vmid]: false }));
                }}>
                  <option value="">Choose an action</option>
                  {!configured && <option value="create">Create resource</option>}
                  {[...nameMatches, ...possible.filter(resource => !nameMatches.includes(resource))].map(resource =>
                    <option key={resource.id} value={resource.id}>
                      {resource.display_name} ({resource.id}){configured ? ' · pilot' : nameMatches.includes(resource) ? ' · same name' : ''}
                    </option>)}
                </select>
                {!configured && nameMatches.length > 1 && <span>Multiple resources share this name.</span>}
              </label>}
              {hosts.length > 0 && <div>
                <p>Recorded hosting: {hosts.map(id => resources.find(resource => resource.id === id)?.display_name ?? id).join(', ')}.</p>
                <label className="discovery-confirmation"><input type="checkbox" disabled={pending}
                  checked={reviewedHosts[item.vmid] ?? false}
                  onChange={event => {
                    const value = event.target.checked;
                    setReviewedHosts(current => ({ ...current, [item.vmid]: value }));
                  }} />I confirm that the listed manual hosting links should close because they differ from Proxmox.</label>
              </div>}
            </td>}
            <td>{answer?.state === 'approved'
              ? <div className="page-actions">
                <Link to={'/inventory/' + encodeURIComponent(answer.resource_id)}><Icon name="details" /> Open resource {label} {item.vmid}</Link>
                <Link to={'/inventory/map?resource=' + encodeURIComponent(answer.resource_id)}><Icon name="map" /> View on map</Link>
              </div>
              : answer?.state === 'review' ? reasons[answer.reason] ?? 'Review required.' : '—'}</td>
          </tr>;
        })}</tbody>
      </table></div>}
    </section>
  </>;
}
