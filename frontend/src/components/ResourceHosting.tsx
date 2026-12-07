import { Icon } from './Icon';
import { useCallback, useId, useRef, useState } from 'react';
import { Link } from 'react-router';
import { ApiError, errorMessage } from '../api/client';
import type { Resource } from '../api/contracts';
import { resourceTypes } from '../api/contracts';
import { getHostingOptions, getResourceHosts, updateResource } from '../api/inventory';
import { useRemote } from '../api/useRemote';
import { useSession } from '../auth/SessionProvider';
import { ErrorNotice, Loading } from './Feedback';

export function ResourceHostField({ id, draft, onChange, label = 'Hosted on' }: {
  id: string;
  label?: string;
  draft?: string | null;
  onChange: (hostId?: string | null) => void;
}) {
  const load = useCallback((signal: AbortSignal) => getHostingOptions(id, signal), [id]);
  const { result, retry } = useRemote(load);
  const field = useId();
  const note = useId();
  if (result.status === 'loading') return <Loading label="Loading hosting…" />;
  if (result.status === 'error') return <ErrorNotice message={errorMessage(result.error)} retry={retry} />;
  const { current, options, editable } = result.data;
  if (!editable) return <div>
    <label htmlFor={field}>{label}</label>
    <select id={field} disabled aria-describedby={note}>
      <option>{current.length ? current.map(host => host.display_name).join(', ') : 'No visible host'}</option>
    </select>
    <p className="context-note" id={note}>This hosting assignment cannot be changed in this form.</p>
  </div>;
  const original = current[0]?.id ?? '';
  const hosts = [...options, ...current.filter(host => !options.some(option => option.id === host.id))];
  return <div>
    <label htmlFor={field}>{label}</label>
    <select id={field} value={draft === undefined ? original : draft ?? ''}
      onChange={event => {
        const hostId = event.target.value;
        onChange(hostId === original ? undefined : hostId || null);
      }}>
      <option value="">No host</option>
      {hosts.map(host => <option key={host.id} value={host.id}>
        {host.display_name} ({resourceTypes[host.resource_type] ?? host.resource_type})
      </option>)}
    </select>
  </div>;
}

export function ResourceHosting({ resource, canEdit, onSaved }: {
  resource: Resource;
  canEdit: boolean;
  onSaved: (resource: Resource) => void;
}) {
  const { expire } = useSession();
  const id = resource.id;
  const heading = useId();
  const load = useCallback((signal: AbortSignal) => getResourceHosts(id, signal), [id]);
  const { result, retry } = useRemote(load);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<string | null>();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string>();
  const busy = useRef(false);

  function close() {
    setEditing(false);
    setDraft(undefined);
    setError(undefined);
  }

  async function save() {
    if (busy.current || !canEdit || draft === undefined) return;
    busy.current = true;
    setPending(true);
    setError(undefined);
    try {
      const updated = await updateResource(id, {
        display_name: resource.display_name,
        resource_type: resource.resource_type,
        description: resource.description,
        administrative_state: resource.administrative_state,
      }, resource.row_version, undefined, draft);
      onSaved(updated);
      close();
      retry();
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 401) expire();
      else setError(errorMessage(failure));
    } finally {
      busy.current = false;
      setPending(false);
    }
  }

  return <section aria-labelledby={heading}>
    <h3 id={heading}>Hosted on</h3>
    {result.status === 'loading' && <Loading label="Loading hosting…" />}
    {result.status === 'error' && <ErrorNotice message={errorMessage(result.error)} retry={retry} />}
    {result.status === 'success' && (result.data.length ? <ul className="resource-network-list">
      {result.data.map(host => <li key={host.id}>
        <Link className="resource-link" to={'/inventory/' + encodeURIComponent(host.id)}><Icon name="details" /> {host.display_name}</Link>
        {host.managed_by_proxmox && <span className="muted">Managed by Proxmox</span>}
      </li>)}
    </ul> : <p>No visible host.</p>)}
    {canEdit && !editing && result.status === 'success' && !result.data.some(host => host.managed_by_proxmox) &&
      <button type="button" className="button button-secondary" onClick={() => setEditing(true)}>
        <Icon name={result.data.length ? 'edit' : 'add'} /> {result.data.length ? 'Change host' : 'Set host'}
      </button>}
    {editing && <form onSubmit={event => { event.preventDefault(); void save(); }} aria-busy={pending}>
      <fieldset className="hosting-fields" disabled={pending || !canEdit}>
        <ResourceHostField id={id} label="Host" draft={draft} onChange={setDraft} />
      </fieldset>
      {error && <ErrorNotice message={error} />}
      <div className="page-actions">
        <button type="submit" className="button" disabled={pending || !canEdit || draft === undefined}><Icon name="save" /> Save hosting</button>
        <button type="button" className="button button-secondary" disabled={pending} onClick={close}><Icon name="cancel" /> Cancel</button>
      </div>
    </form>}
  </section>;
}
