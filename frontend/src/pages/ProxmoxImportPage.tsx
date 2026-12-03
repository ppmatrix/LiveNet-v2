import { useState } from 'react';
import { Link } from 'react-router';
import { ApiError, errorMessage } from '../api/client';
import {
  approveProxmoxCandidates, getInventoryMap, listProxmoxCandidates,
  type MapResource, type ProxmoxApproval, type ProxmoxTopologyResult,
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
  topology_changed: 'A topologia ou as VMs selecionadas mudaram. Atualize os candidatos.',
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
  const [selected, setSelected] = useState<number[]>([]);
  const [answers, setAnswers] = useState<ProxmoxApproval[]>([]);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string>();
  const candidates = result.status === 'success' ? result.data : undefined;
  const items = candidates?.items ?? [];
  const resources = inventory.status === 'success' ? inventory.data.resources : [];
  const choices = (type: string) => resources.filter(resource => resource.resource_type === type);
  const topology = candidates?.topology;
  const selection = items.filter(item => selected.includes(item.vmid));

  async function approve() {
    if (!topology?.nodes.length) return;
    setPending(true);
    setError(undefined);
    try {
      const decisions = await approveProxmoxCandidates(selection, {
        ...topology, node_resource_ids: Object.fromEntries(
          Object.entries(nodeIds).filter(([node, id]) => id && topology.nodes.includes(node)),
        ),
        ...(clusterId ? { cluster_resource_id: clusterId } : {}),
        ...(networkId ? { network_resource_id: networkId } : {}),
      });
      setAnswers(decisions.items);
      setTopologyResult(decisions.topology);
      if (decisions.topology.state === 'approved') setSelected([]);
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
      <p className="muted">Reveja o cluster, os nós e as VMs que pretende adicionar ou associar ao Inventário.</p></div></div>
    <section className="surface detail-panel">
      <div className="page-actions">
        <button type="button" className="button button-secondary" disabled={pending || result.status === 'loading'}
          onClick={() => {
            setSelected([]); setAnswers([]); setError(undefined); setTopologyResult(undefined);
            retry(); refreshInventory();
          }}>Atualizar candidatos</button>
        {canApprove && <button type="button" className="button"
          disabled={pending || !topology?.nodes.length || inventory.status !== 'success'}
          onClick={() => void approve()}>{pending ? 'A aprovar…' : selection.length
            ? `Aprovar topologia e VMs (${selection.length})` : 'Aprovar topologia'}</button>}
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
      {result.status === 'success' && !items.length && <p>Sem VMs QEMU acessíveis ao token.</p>}
      {items.length > 0 && <div className="table-scroll"><table>
        <caption className="sr-only">Candidatos Proxmox</caption>
        <thead><tr>{canApprove && <th scope="col">Selecionar</th>}<th scope="col">Nome</th>
          <th scope="col">VMID</th><th scope="col">Nó</th><th scope="col">Resultado</th></tr></thead>
        <tbody>{items.map(item => {
          const checked = selected.includes(item.vmid);
          const answer = answers.find(row => row.vmid === item.vmid);
          return <tr key={item.vmid}>
            {canApprove && <td><input type="checkbox" className="proxmox-candidate-select"
              aria-label={`Selecionar VM ${item.vmid}`} checked={checked}
              disabled={pending || (!checked && selection.length >= 20)}
              onChange={() => setSelected(value => checked ? value.filter(id => id !== item.vmid) : [...value, item.vmid])} /></td>}
            <td>{item.name}</td><td>{item.vmid}</td><td>{item.node}</td>
            <td>{answer?.state === 'approved'
              ? <div className="page-actions">
                <Link to={'/inventory/' + encodeURIComponent(answer.resource_id)}>Abrir ficha da VM {item.vmid}</Link>
                <Link to={'/inventory/map?resource=' + encodeURIComponent(answer.resource_id)}>Ver no Mapa</Link>
              </div>
              : answer?.state === 'review' ? reasons[answer.reason] ?? 'Revisão necessária.' : '—'}</td>
          </tr>;
        })}</tbody>
      </table></div>}
    </section>
  </>;
}
