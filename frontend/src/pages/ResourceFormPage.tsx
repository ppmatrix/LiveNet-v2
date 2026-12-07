import { useCallback, useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { useNavigate, useParams } from 'react-router';
import { ApiError, errorMessage } from '../api/client';
import { administrativeStates, resourceTypes, SSH_ALIAS, supportsManualHosting } from '../api/contracts';
import type { Resource } from '../api/contracts';
import type { ResourceInput } from '../api/inventory';
import { createResource, getHostingOptions, getResource, resourceImageUrl, updateResource, validResourceLink } from '../api/inventory';
import { useRemote } from '../api/useRemote';
import { useSession } from '../auth/SessionProvider';
import { ErrorNotice, Loading } from '../components/Feedback';

export function ResourceForm({ resource, candidateSave, onPendingChange }: { resource?: Resource; candidateSave?: (data: ResourceInput) => Promise<Resource>; onPendingChange?: (pending: boolean) => void }) {
  const navigate = useNavigate();
  const { expire } = useSession();
  const [name, setName] = useState(resource?.display_name || '');
  const [type, setType] = useState(resource?.resource_type || (candidateSave ? '' : 'virtual_machine'));
  const [description, setDescription] = useState(resource?.description || '');
  const [notes, setNotes] = useState(resource?.notes ?? '');
  const [sshAlias, setSshAlias] = useState(resource?.ssh_alias ?? '');
  const [link, setLink] = useState(resource?.link ?? '');
  const [linkError, setLinkError] = useState(false);
  const [image, setImage] = useState<File | null>();
  const [previewUrl, setPreviewUrl] = useState<string>();
  const [imageError, setImageError] = useState<string | null>(null);
  const imageInput = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (!image) {
      setPreviewUrl(undefined);
      return;
    }
    const url = URL.createObjectURL(image);
    setPreviewUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [image]);
  const imageUrl = image ? previewUrl : image === undefined && resource?.has_image ? resourceImageUrl(resource.id) : undefined;
  const [aliasError, setAliasError] = useState(false);
  const [state, setState] = useState(resource?.administrative_state || 'active');
  const [hostedOn, setHostedOn] = useState<string | null>();
  const canEditHosting = resource !== undefined && supportsManualHosting(resource.resource_type) && supportsManualHosting(type);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [nameError, setNameError] = useState(false);
  const [blocked, setBlocked] = useState(false);
  const busy = useRef(false);
  const cancelTo = candidateSave ? '/discovery' : resource ? '/inventory/' + encodeURIComponent(resource.id) : '/inventory';

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy.current || blocked) return;
    const invalidName = !name.trim() || name.trim().length > 255;
    setNameError(invalidName);
    const invalidAlias = Boolean(sshAlias) && !SSH_ALIAS.test(sshAlias);
    setAliasError(invalidAlias);
    const invalidLink = Boolean(link.trim()) && !validResourceLink(link.trim());
    setLinkError(invalidLink);
    if (invalidName || invalidAlias || invalidLink || imageError) return;
    if (!Object.hasOwn(resourceTypes,type)) { setError('Review the candidate and select a resource type.'); return; }
    busy.current = true;
    onPendingChange?.(true);
    setPending(true);
    setError(null);
    try {
      const data = { display_name: name.trim(), resource_type: type,
        description: description || null, administrative_state: state,
        ...(!candidateSave && { notes: notes || null, ssh_alias: sshAlias || null }),
        ...(resource && (link.trim() || resource.link) && { link: link.trim() || null }) };
      const saved = candidateSave ? await candidateSave(data) : resource
        ? await updateResource(resource.id, data, resource.row_version, image, canEditHosting ? hostedOn : undefined)
        : await createResource(data);
      navigate('/inventory/' + encodeURIComponent(saved.id));
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 401) { expire(); return; }
      const uncertain = !(failure instanceof ApiError) || failure.status === 0 || failure.status >= 500;
      setBlocked(uncertain || (failure instanceof ApiError && failure.status === 409));
      setError(uncertain
        ? 'Could not confirm the result. Your entries are still in the form. Cancel and check Inventory before trying again.'
        : errorMessage(failure));
    } finally { busy.current = false; setPending(false); onPendingChange?.(false); }
  }

  return <>
    <div className="page-heading"><div><p className="eyebrow">INVENTORY</p>
      <h1>{candidateSave ? 'Add candidate to Inventory' : resource ? 'Edit resource' : 'Add resource'}</h1>
      <p className="muted">Enter the administrative details for this resource.</p></div></div>
    <section className="surface detail-panel resource-form">
      {error && <ErrorNotice message={error} />}
      <form onSubmit={submit} noValidate aria-busy={pending}>
        <fieldset disabled={pending}>
          <legend className="sr-only">Resource details</legend>
          <div><label htmlFor="resource-name">Name</label>
            <div className="resource-name-row">
              {imageUrl && <img className="resource-name-image" src={imageUrl} alt="Resource image preview" />}
              <input id="resource-name" value={name} onChange={event => setName(event.target.value)} required maxLength={255}
                aria-invalid={nameError} aria-describedby={nameError ? 'resource-name-error' : undefined} />
            </div>
            {nameError && <p className="field-error" id="resource-name-error" role="alert">Enter a name between 1 and 255 characters.</p>}</div>
          <div><label htmlFor="resource-form-type">Resource type</label>
            <select id="resource-form-type" value={type} onChange={event => setType(event.target.value)} required>
              {candidateSave && <option value="">Select a resource type</option>}{Object.entries(resourceTypes).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select></div>
          {resource && canEditHosting &&
            <ResourceHostField id={resource.id} draft={hostedOn} onChange={setHostedOn} />}
          <div><label htmlFor="resource-description">Description</label>
            <textarea id="resource-description" value={description} onChange={event => setDescription(event.target.value)} rows={4} /></div>
          <div><label htmlFor="resource-form-state">Administrative status</label>
            <select id="resource-form-state" value={state} onChange={event => setState(event.target.value)} required aria-describedby="administrative-state-help">
              {Object.entries(administrativeStates).filter(([value]) => value !== 'archived' && (!candidateSave || value === 'active'))
                .map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
            <p className="context-note" id="administrative-state-help">Availability is tracked separately from administrative status.</p></div>
          {!candidateSave && <>
            <div><label htmlFor="resource-notes">Notes</label>
              <textarea id="resource-notes" value={notes} onChange={event => setNotes(event.target.value)} rows={4} maxLength={10000} /></div>
            <div><label htmlFor="resource-ssh-alias">SSH alias</label>
              <input id="resource-ssh-alias" value={sshAlias} onChange={event => setSshAlias(event.target.value)}
                maxLength={253} spellCheck={false} aria-invalid={aliasError} aria-describedby="resource-ssh-alias-help" />
              <p className={aliasError ? 'field-error' : 'context-note'} id="resource-ssh-alias-help" role={aliasError ? 'alert' : undefined}>
                {aliasError ? 'Enter one SSH alias without spaces, options, or other arguments.' : 'Use the OpenSSH alias from your administration computer.'}</p></div>
          </>}
          {resource && <>
            <div><label htmlFor="resource-link">Link</label>
              <input id="resource-link" type="url" value={link} maxLength={2048} spellCheck={false}
                onChange={event => setLink(event.target.value)} aria-invalid={linkError}
                aria-describedby={linkError ? 'resource-link-error' : undefined} />
              {linkError && <p className="field-error" id="resource-link-error" role="alert">Enter a valid HTTP or HTTPS URL without credentials.</p>}
            </div>
            <div><label htmlFor="resource-image">Image</label>
              <input id="resource-image" ref={imageInput} type="file" hidden accept="image/jpeg,image/png,image/webp"
                aria-describedby="resource-image-help" onChange={event => {
                  const file = event.target.files?.[0];
                  if (!file) return;
                  setImage(file);
                  setImageError(file.size > 768 * 1024 ? 'Choose an image no larger than 768 KiB.' : null);
                }} />
              <button className="button button-secondary" type="button" aria-describedby="resource-image-help"
                onClick={() => imageInput.current?.click()}>{imageUrl ? 'Replace image' : 'Choose image'}</button>
              <p className={imageError ? 'field-error' : 'context-note'} id="resource-image-help" role={imageError ? 'alert' : undefined}>
                {imageError ?? 'JPEG, PNG or WebP, up to 768 KiB and 4096 pixels per side.'}</p>
              {(image || (image === undefined && resource.has_image)) && <button className="button button-secondary" type="button" onClick={() => {
                if (imageInput.current) imageInput.current.value = '';
                setImage(image ? undefined : null);
                setImageError(null);
              }}>{image ? 'Discard new image' : 'Remove image'}</button>}
              {image === null && <button className="button button-secondary" type="button" onClick={() => setImage(undefined)}>Undo image removal</button>}
            </div>
          </>}
        </fieldset>
        <div className="page-actions"><button className="button" type="submit" disabled={pending || blocked}>{pending ? 'Saving…' : 'Save resource'}</button>
          <button className="button button-secondary" type="button" disabled={pending} onClick={() => navigate(cancelTo)}>Cancel</button></div>
      </form>
    </section>
  </>;
}

function ResourceHostField({ id, draft, onChange }: {
  id: string;
  draft?: string | null;
  onChange: (hostId?: string | null) => void;
}) {
  const load = useCallback((signal: AbortSignal) => getHostingOptions(id, signal), [id]);
  const { result, retry } = useRemote(load);
  if (result.status === 'loading') return <Loading label="Loading hosting…" />;
  if (result.status === 'error') return <ErrorNotice message={errorMessage(result.error)} retry={retry} />;
  const { current, options, editable } = result.data;
  if (!editable) return <div>
    <label htmlFor="resource-hosted-on">Hosted on</label>
    <select id="resource-hosted-on" disabled aria-describedby="resource-hosting-note">
      <option>{current.length ? current.map(host => host.display_name).join(', ') : 'No visible host'}</option>
    </select>
    <p className="context-note" id="resource-hosting-note">This hosting assignment cannot be changed in this form.</p>
  </div>;
  const original = current[0]?.id ?? '';
  const hosts = [...options, ...current.filter(host => !options.some(option => option.id === host.id))];
  return <div>
    <label htmlFor="resource-hosted-on">Hosted on</label>
    <select id="resource-hosted-on" value={draft === undefined ? original : draft ?? ''}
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

export function ResourceCreatePage() {
  const { session } = useSession();
  if (!session.user?.roles.includes('inventory_editor')) return <ErrorNotice message="You do not have permission to edit resources." />;
  return <ResourceForm />;
}

function EditableResource({ id }: { id: string }) {
  const load = useCallback((signal: AbortSignal) => getResource(id, signal), [id]);
  const { result, retry } = useRemote(load);
  if (result.status === 'loading') return <Loading label="Loading resource…" />;
  if (result.status === 'error') return <ErrorNotice message={errorMessage(result.error)}
    retry={result.error instanceof ApiError && [403, 404].includes(result.error.status) ? undefined : retry} />;
  if (result.data.archived_at || result.data.administrative_state === 'archived') return <ErrorNotice message="Archived resources cannot be edited." />;
  return <ResourceForm key={result.data.id} resource={result.data} />;
}

export function ResourceEditPage() {
  const { resourceId = '' } = useParams();
  const { session } = useSession();
  if (!session.user?.roles.includes('inventory_editor')) return <ErrorNotice message="You do not have permission to edit resources." />;
  return <EditableResource key={resourceId} id={resourceId} />;
}
