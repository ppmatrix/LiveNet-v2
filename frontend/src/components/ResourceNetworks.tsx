import { useCallback, useId, useState } from 'react';
import { Link } from 'react-router';
import { ApiError, errorMessage } from '../api/client';
import { getResources, getResourceNetworks, saveResourceNetwork } from '../api/inventory';
import type { NetworkLink } from '../api/inventory';
import { useRemote } from '../api/useRemote';
import { useSession } from '../auth/SessionProvider';
import { ErrorNotice, Loading } from './Feedback';

export function ResourceNetworks({ resourceId, canEdit }: { resourceId: string; canEdit: boolean }) {
  const load = useCallback((signal: AbortSignal) => getResourceNetworks(resourceId, signal), [resourceId]);
  const { result, retry } = useRemote(load);
  const [dialog, setDialog] = useState<{ previous?: NetworkLink }>();
  const heading = useId();
  return <section className="surface detail-panel attributes-panel" aria-labelledby={heading}>
    <h2 id={heading}>Redes</h2>
    {result.status === 'loading' && <Loading label="A consultar ligações à rede…" />}
    {result.status === 'error' && <p>
      Não foi possível confirmar as ligações à rede. <button type="button" className="button button-secondary"
        onClick={retry}>Consultar novamente</button>
    </p>}
    {result.status === 'success' && (result.data.length ? <ul className="resource-network-list">
      {result.data.map(network => <li key={network.id}>
        <Link className="resource-link" to={'/inventory/' + encodeURIComponent(network.id)}>{network.display_name}</Link>
        {canEdit && network.editable && !dialog && <button type="button" className="button button-secondary"
          onClick={() => setDialog({ previous: network })}>Alterar ligação a {network.display_name}</button>}
      </li>)}
    </ul> : <p>Sem ligações de rede registadas.</p>)}
    {canEdit && !dialog && result.status === 'success' &&
      <button type="button" className="button button-secondary" onClick={() => setDialog({})}>Ligar a rede</button>}
    {canEdit && dialog && <NetworkForm resourceId={resourceId} previous={dialog.previous}
      onCancel={() => setDialog(undefined)} onSaved={() => {setDialog(undefined);retry();}} />}
  </section>;
}

async function listActiveNetworks(signal: AbortSignal) {
  const perPage = 100;
  const first = await getResources({page:1,per_page:perPage,resource_type:'network',administrative_state:'active'},signal);
  const rest = await Promise.all(Array.from({length:Math.ceil(first.total/first.per_page)-1},(_,index) =>
    getResources({page:index+2,per_page:first.per_page,resource_type:'network',administrative_state:'active'},signal)
  ));
  return [first,...rest].flatMap(page => page.items).filter(resource => !resource.archived_at);
}

function NetworkForm({ resourceId, previous, onCancel, onSaved }: {
  resourceId: string; previous?: NetworkLink; onCancel: () => void; onSaved: () => void;
}) {
  const { expire } = useSession();
  const { result, retry } = useRemote(listActiveNetworks);
  const [selected, setSelected] = useState(previous?.id ?? '');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string>();
  const field = useId();
  const networks = result.status === 'success' ? result.data : [];
  const valid = networks.some(network => network.id === selected);
  async function save() {
    if (pending || !valid) return;
    setPending(true);setError(undefined);
    try {
      await saveResourceNetwork(resourceId,selected,previous?.id);
      onSaved();
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 401) expire();
      else setError(errorMessage(failure));
    } finally {setPending(false);}
  }
  return <form onSubmit={event => {event.preventDefault();void save();}}>
    {previous && <p>Alterar ligação a {previous.display_name}.</p>}
    {result.status === 'loading' && <Loading label="A consultar redes existentes…" />}
    {result.status === 'error' && <ErrorNotice message={errorMessage(result.error)} retry={retry} />}
    {result.status === 'success' && networks.length === 0 && <p>Sem redes ativas no Inventário.</p>}
    <label htmlFor={field}>Rede existente</label>
    <select id={field} value={valid ? selected : ''} disabled={pending || !networks.length}
      onChange={event => setSelected(event.target.value)}>
      <option value="">Selecione uma rede</option>
      {networks.map(network => <option key={network.id} value={network.id}>{network.display_name}</option>)}
    </select>
    {error && <ErrorNotice message={error} />}
    <div className="page-actions">
      <button type="submit" className="button" disabled={pending || !valid}>Guardar ligação</button>
      <button type="button" className="button button-secondary" disabled={pending} onClick={onCancel}>Cancelar</button>
    </div>
  </form>;
}
