import { useState } from 'react';
import { Link } from 'react-router';
import { ApiError, errorMessage } from '../api/client';
import { approveProxmoxCandidates, listProxmoxCandidates, type ProxmoxApproval } from '../api/inventory';
import { useRemote } from '../api/useRemote';
import { useSession } from '../auth/SessionProvider';
import { ErrorNotice, Loading } from '../components/Feedback';

const reasons: Record<string, string> = {
  candidate_changed: 'O candidato mudou ou deixou de estar acessível. Atualize a lista.',
  hosting_conflict: 'Existe uma relação de alojamento incompatível. Reveja o alojamento no Inventário.',
  association_required: 'Já existe uma ficha com este nome. Confirme e configure a associação pelo UUID.',
  identity_conflict: 'Existem associações de identidade incompatíveis. Reveja a configuração.',
  resource_not_editable: 'Uma ficha associada está indisponível para edição.',
};

function message(error: unknown) {
  if (error instanceof ApiError) {
    if (error.code === 'proxmox_not_configured') return 'A importação Proxmox está por configurar.';
    if (error.code === 'proxmox_unavailable') return 'Não foi possível consultar o Proxmox.';
  }
  return errorMessage(error);
}

export function ProxmoxImportPage() {
  const { session, expire } = useSession();
  const canApprove = session.user?.roles.includes('inventory_editor');
  const { result, retry } = useRemote(listProxmoxCandidates);
  const [selected, setSelected] = useState<number[]>([]);
  const [answers, setAnswers] = useState<ProxmoxApproval[]>([]);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string>();
  const items = result.status === 'success' ? result.data : [];
  const selection = items.filter(item => selected.includes(item.vmid));

  async function approve() {
    setPending(true);
    setError(undefined);
    try {
      const decisions = await approveProxmoxCandidates(selection);
      setAnswers(decisions);
      setSelected([]);
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 401) expire();
      else setError(message(failure));
    } finally {
      setPending(false);
    }
  }

  return <>
    <Link className="back-link" to="/inventory">← Voltar ao inventário</Link>
    <div className="page-heading"><div><h1>Importar VMs Proxmox</h1>
      <p className="muted">Confirme os candidatos antes de os adicionar ou associar ao Inventário.</p></div></div>
    <section className="surface detail-panel">
      <div className="page-actions">
        <button type="button" className="button button-secondary" disabled={pending || result.status === 'loading'}
          onClick={() => { setSelected([]); setAnswers([]); setError(undefined); retry(); }}>Atualizar candidatos</button>
        {canApprove && <button type="button" className="button" disabled={pending || !selection.length}
          onClick={() => void approve()}>{pending ? 'A aprovar…' : `Aprovar selecionadas (${selection.length})`}</button>}
      </div>
      {result.status === 'loading' && <Loading label="A consultar o Proxmox…" />}
      {result.status === 'error' && <ErrorNotice message={message(result.error)} />}
      {error && <ErrorNotice message={error} />}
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
