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
  candidate_changed: 'O candidato mudou ou deixou de estar acessível. Atualize a lista.',
  hosting_conflict: 'Existe uma relação de alojamento incompatível. Reveja o alojamento no Inventário.',
  association_required: 'Já existe uma ficha com este nome. Confirme a associação à ficha existente.',
  identity_conflict: 'Existem associações de identidade incompatíveis. Reveja a configuração.',
  resource_not_editable: 'Uma ficha associada está indisponível para edição.',
  topology_changed: 'A topologia ou os convidados selecionados mudaram. Atualize os candidatos.',
  member_of_conflict: 'Existe uma pertença incompatível.',
  connected_to_conflict: 'O cluster tem uma ligação de rede incompatível com a escolha.',
  relation_scheduled: 'Já existe uma relação equivalente com início futuro.',
  network_not_editable: 'A rede escolhida está indisponível para associação.',
};

function message(error: unknown) {
  if (error instanceof ApiError) {
    if (error.code === 'proxmox_not_configured') return 'A importação Proxmox está por configurar.';
    if (error.code === 'proxmox_unavailable') return 'Não foi possível consultar o Proxmox.';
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
    result.subject && `Ficha: ${result.subject}.`,
    result.expected && `Destino esperado: ${result.expected}.`,
    result.current_source && result.current_target && `Relação registada: ${result.current_source} → ${result.current_target}.`,
    result.valid_from && `Válida desde ${new Date(result.valid_from).toLocaleString('pt-PT')}.`,
  ].filter(Boolean);
  return [reasons[result.reason] ?? 'Revisão necessária.', ...detail].join(' ');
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
    <Link className="back-link" to="/inventory">← Voltar ao inventário</Link>
    <div className="page-heading"><div><h1>Importar do Proxmox</h1>
      <p className="muted">Reveja a topologia, as VMs e os contentores que pretende adicionar ou associar ao Inventário.</p></div></div>
    <section className="surface detail-panel">
      <div className="page-actions">
        <button type="button" className="button button-secondary" disabled={pending || result.status === 'loading'}
          onClick={() => {
            setSelected([]); setAnswers([]); setDecisions({}); setReviewedHosts({});
            setError(undefined); setTopologyResult(undefined);
            retry(); refreshInventory();
          }}>Atualizar candidatos</button>
        {canApprove && <button type="button" className="button"
          disabled={pending || pendingReview || !topology?.nodes.length || inventory.status !== 'success'}
          onClick={() => void approve()}>{pending ? 'A aprovar…' : selection.length
            ? `Aprovar topologia e entradas (${selection.length})` : 'Aprovar topologia'}</button>}
      </div>
      {result.status === 'loading' && <Loading label="A consultar o Proxmox…" />}
      {result.status === 'error' && <ErrorNotice message={message(result.error)} />}
      {error && <ErrorNotice message={error} />}
      {canApprove && inventory.status === 'error' && <ErrorNotice message="Não foi possível consultar as fichas do Inventário." />}
      {topologyResult?.state === 'review' && <ErrorNotice message={topologyMessage(topologyResult)} />}
      {topologyResult?.state === 'approved' &&
        <p role="status">Topologia aprovada. <Link to={'/inventory/map?resource='
          + encodeURIComponent(topologyResult.resource_id)}>Ver cluster no Mapa</Link></p>}
      {topology && <>
        <h2>Topologia do cluster {topology.cluster_id}</h2>
        <p>{topology.nodes.length ? topology.nodes.join(', ') : 'Sem nós confirmados pelo Proxmox.'}</p>
        {canApprove && topology.nodes.length > 0 && inventory.status === 'success' &&
          <fieldset disabled={pending}>
            <legend>Associações no Inventário</legend>
            <p className="muted">Escolha a ficha correspondente quando já existir um registo manual.</p>
            <Association label="Ficha do cluster" options={choices('cluster')} value={clusterId}
              onChange={setClusterId} automatic="Reutilizar por identidade ou criar" />
            {topology.nodes.map(node => <Association key={node} label={`Ficha de ${node}`}
              options={choices('physical_host')} value={nodeIds[node] ?? ''}
              onChange={id => setNodeIds(current => ({ ...current, [node]: id }))}
              automatic="Reutilizar por identidade ou criar" />)}
            <Association label="Rede do cluster" options={choices('network')} value={networkId}
              onChange={setNetworkId} automatic="Manter a ligação existente, se houver" />
          </fieldset>}
      </>}
      {candidates && <>
        <h2>VMs e contentores</h2>
        <p>O Proxmox só devolve os convidados legíveis pelo token. A lista de nós não confirma a cobertura dos convidados.</p>
        {candidates.visibility.known_missing > 0 && <p role="status">
          Associações conhecidas ausentes da resposta do Proxmox: {candidates.visibility.known_missing}.
          Os alojamentos já confirmados são conservados.
        </p>}
        {candidates.visibility.templates_excluded > 0 && <p>Modelos excluídos pelo LiveNet: {candidates.visibility.templates_excluded}.</p>}
        <div className="page-actions">
          <label>Tipo de convidado
            <select value={filter} disabled={pending} onChange={event => { setFilter(event.target.value); setSelected([]); }}>
              <option value="all">Todos</option><option value="qemu">VMs QEMU</option><option value="lxc">Contentores LXC</option>
            </select>
          </label>
          <label>Nó Proxmox
            <select value={nodeFilter} disabled={pending} onChange={event => { setNodeFilter(event.target.value); setSelected([]); }}>
              <option value="">Todos os nós</option>{topology?.nodes.map(node => <option key={node}>{node}</option>)}
            </select>
          </label>
        </div>
        <p>{shown.length} de {items.length} convidados devolvidos. Os filtros do LiveNet afetam apenas esta vista.</p>
      </>}
      {candidates && !items.length && <p>O token não devolveu VMs ou contentores.</p>}
      {pendingReview && <p>Confirme a associação ou criação de todas as entradas selecionadas.</p>}
      {shown.length > 0 && <div className="table-scroll"><table>
        <caption className="sr-only">Candidatos Proxmox</caption>
        <thead><tr>{canApprove && <th scope="col">Selecionar</th>}<th scope="col">Nome</th>
          <th scope="col">VMID</th><th scope="col">Tipo</th><th scope="col">Nó</th>
          {canApprove && <th scope="col">Ficha no Inventário</th>}<th scope="col">Resultado</th></tr></thead>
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
              aria-label={`Selecionar ${label} ${item.vmid}`} checked={checked}
              disabled={pending || (!checked && selection.length >= 20)}
              onChange={() => setSelected(value => checked ? value.filter(id => id !== item.vmid) : [...value, item.vmid])} /></td>}
            <td>{item.name}</td><td>{item.vmid}</td><td>{item.kind === 'qemu' ? 'VM QEMU' : 'Contentor LXC'}</td><td>{item.node}</td>
            {canApprove && <td>
              {bound ? <Link to={'/inventory/' + encodeURIComponent(bound)}>
                {resources.find(resource => resource.id === bound)?.display_name ?? 'Ficha associada'}
              </Link> : <label>
                <select aria-label={`Ficha para ${label} ${item.vmid}`} value={choice ?? ''} disabled={pending} onChange={event => {
                  const value = event.target.value;
                  setDecisions(current => ({ ...current, [item.vmid]: value }));
                  setReviewedHosts(current => ({ ...current, [item.vmid]: false }));
                }}>
                  <option value="">Escolher ação</option>
                  {!configured && <option value="create">Criar ficha nova</option>}
                  {[...nameMatches, ...possible.filter(resource => !nameMatches.includes(resource))].map(resource =>
                    <option key={resource.id} value={resource.id}>
                      {resource.display_name} ({resource.id}){configured ? ' · piloto' : nameMatches.includes(resource) ? ' · nome igual' : ''}
                    </option>)}
                </select>
                {!configured && nameMatches.length > 1 && <span>Várias fichas com o mesmo nome.</span>}
              </label>}
              {hosts.length > 0 && <div>
                <p>Alojamento registado: {hosts.map(id => resources.find(resource => resource.id === id)?.display_name ?? id).join(', ')}.</p>
                <label className="discovery-confirmation"><input type="checkbox" disabled={pending}
                  checked={reviewedHosts[item.vmid] ?? false}
                  onChange={event => {
                    const value = event.target.checked;
                    setReviewedHosts(current => ({ ...current, [item.vmid]: value }));
                  }} />Confirmo terminar os alojamentos manuais listados que divergem do Proxmox.</label>
              </div>}
            </td>}
            <td>{answer?.state === 'approved'
              ? <div className="page-actions">
                <Link to={'/inventory/' + encodeURIComponent(answer.resource_id)}>Abrir ficha {label} {item.vmid}</Link>
                <Link to={'/inventory/map?resource=' + encodeURIComponent(answer.resource_id)}>Ver no Mapa</Link>
              </div>
              : answer?.state === 'review' ? reasons[answer.reason] ?? 'Revisão necessária.' : '—'}</td>
          </tr>;
        })}</tbody>
      </table></div>}
    </section>
  </>;
}
