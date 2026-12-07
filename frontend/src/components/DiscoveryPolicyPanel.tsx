import { Icon } from './Icon';
import { useState } from 'react';
import { Link } from 'react-router';
import { ApiError, errorMessage } from '../api/client';
import { getAdminDiscoveryPolicy, saveAdminDiscoveryPolicy, type DiscoveryPolicy } from '../api/discovery';
import { useRemote } from '../api/useRemote';
import { useSession } from '../auth/SessionProvider';
import { ErrorNotice, Loading } from './Feedback';

const limits = [
  ['max_targets', 'Targets per run', 1, 256, 1],
  ['concurrency', 'Concurrent connections', 1, 3, 1],
  ['target_timeout', 'Connection timeout (s)', 0.1, 5, 0.1],
  ['job_timeout', 'Run time limit (s)', 0.1, 300, 0.1],
  ['max_jobs', 'Running or queued jobs', 1, 4, 1],
] as const;

export function DiscoveryPolicyPanel() {
  const { result, retry } = useRemote(getAdminDiscoveryPolicy);
  return <section className="surface detail-panel resource-form" aria-labelledby="admin-discovery-policy">
    <h2 id="admin-discovery-policy">Discovery scope</h2>
    {result.status === 'loading' && <Loading label="Loading Discovery scope…" />}
    {result.status === 'error' && <ErrorNotice message={errorMessage(result.error)} retry={retry} />}
    {result.status === 'success' && (!result.data.policy ? <p>No Discovery policy configured.</p>
      : result.data.editable ? <DiscoveryPolicyForm policy={result.data.policy} refresh={retry} />
        : <><p>Editing through the portal is unavailable in this environment.</p>
          <ul>{result.data.policy.networks.map(net => <li key={net}>
            {net} · TCP {(result.data.policy?.network_ports?.[net] ?? result.data.policy?.ports ?? []).join(', ')}
          </li>)}</ul></>)}
  </section>;
}

function DiscoveryPolicyForm({ policy, refresh }: { policy: DiscoveryPolicy; refresh: () => void }) {
  const { expire } = useSession();
  const [networks, setNetworks] = useState(() => policy.networks
    .map(net => net + ' = ' + (policy.network_ports?.[net] ?? policy.ports).join(', ')).join('\n'));
  const [settings, setSettings] = useState(policy);
  const [pending, setPending] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [uncertain, setUncertain] = useState(false);

  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending || uncertain) return;
    const invalid = event.currentTarget.querySelector<HTMLInputElement>('input:invalid');
    if (invalid) {
      const limit = limits.find(([key]) => invalid.id === 'discovery-policy-' + key);
      if (limit) {
        const [, label, min, max, step] = limit;
        setError(`${label} must be between ${min} and ${max} in steps of ${step}.`);
        invalid.focus();
        return;
      }
    }
    const entries = networks.trim().split(/\r?\n/).filter(line => line.trim()).map(line =>
      line.split('=').map(part => part.trim()));
    if (entries.length === 0 || entries.some(parts => parts.length !== 2 || !parts[0] || !/^\d+(\s*,\s*\d+)*$/.test(parts[1]!))
        || new Set(entries.map(parts => parts[0])).size !== entries.length) {
      setError('Enter one network and its ports per line in the format CIDR = port, port.');
      return;
    }
    const { max_targets, concurrency, target_timeout, job_timeout, max_jobs } = settings;
    setPending(true);
    setError('');
    setNotice('');
    try {
      await saveAdminDiscoveryPolicy({ max_targets, concurrency, target_timeout, job_timeout, max_jobs,
        network_ports: Object.fromEntries(entries.map(([net, ports]) => [net, ports!.split(',').map(Number)])) });
      setNotice('Discovery settings saved.');
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 401) expire();
      else {
        setError(errorMessage(failure));
        setUncertain(!(failure instanceof ApiError) || failure.status === 0 || failure.status >= 500);
      }
    } finally { setPending(false); }
  }

  return <form noValidate onSubmit={save}>
    <fieldset disabled={pending || uncertain}>
      <div><label htmlFor="discovery-networks">Authorized networks and TCP ports</label>
        <textarea id="discovery-networks" aria-describedby="discovery-networks-help" rows={4} maxLength={4096}
          value={networks} onChange={event => setNetworks(event.target.value)} />
        <p className="context-note" id="discovery-networks-help">Enter one private IPv4 network per line, for example 10.10.77.0/24 = 22, 443.</p></div>
      {limits.map(([key, label, min, max, step]) => <div key={key}><label htmlFor={'discovery-policy-' + key}>{label}</label>
        <input id={'discovery-policy-' + key} type="number" min={min} max={max} step={step} required
          value={settings[key] || ''} onChange={event => setSettings(current => ({ ...current, [key]: Number(event.target.value) }))}/>
      </div>)}
      <button className="button" type="submit"><Icon name="save" /> {pending ? 'Saving…' : 'Save Discovery scope'}</button>
    </fieldset>
    {error && <ErrorNotice message={error} retry={uncertain ? refresh : undefined} />}
    {notice && <p role="status">{notice} <Link to="/discovery"><Icon name="discovery" /> Open Discovery</Link></p>}
  </form>;
}
