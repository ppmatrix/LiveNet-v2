import { useState } from 'react';
import { Link } from 'react-router';
import { ApiError, errorMessage } from '../api/client';
import { getAdminDiscoveryPolicy, saveAdminDiscoveryPolicy, type DiscoveryPolicy } from '../api/discovery';
import { useRemote } from '../api/useRemote';
import { useSession } from '../auth/SessionProvider';
import { ErrorNotice, Loading } from './Feedback';

const limits = [
  ['max_targets', 'Alvos por execução', 1, 256, 1],
  ['concurrency', 'Ligações em paralelo', 1, 3, 1],
  ['target_timeout', 'Timeout por ligação (s)', 0.1, 5, 0.1],
  ['job_timeout', 'Duração máxima (s)', 0.1, 300, 0.1],
  ['max_jobs', 'Execuções em curso ou em fila', 1, 4, 1],
] as const;

export function DiscoveryPolicyPanel() {
  const { result, retry } = useRemote(getAdminDiscoveryPolicy);
  return <section className="surface detail-panel resource-form" aria-labelledby="admin-discovery-policy">
    <h2 id="admin-discovery-policy">Âmbito da Descoberta</h2>
    {result.status === 'loading' && <Loading label="A consultar o âmbito da Descoberta…" />}
    {result.status === 'error' && <ErrorNotice message={errorMessage(result.error)} retry={retry} />}
    {result.status === 'success' && (!result.data.policy ? <p>Sem política de Descoberta configurada.</p>
      : result.data.editable ? <DiscoveryPolicyForm policy={result.data.policy} refresh={retry} />
        : <><p>A edição pelo portal está indisponível neste ambiente.</p>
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

  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (pending || uncertain) return;
    const entries = networks.trim().split(/\r?\n/).filter(line => line.trim()).map(line =>
      line.split('=').map(part => part.trim()));
    if (entries.length === 0 || entries.some(parts => parts.length !== 2 || !parts[0] || !/^\d+(\s*,\s*\d+)*$/.test(parts[1]!))
        || new Set(entries.map(parts => parts[0])).size !== entries.length) {
      setError('Indique uma rede e as respetivas portas em cada linha, no formato CIDR = porta, porta.');
      return;
    }
    const { max_targets, concurrency, target_timeout, job_timeout, max_jobs } = settings;
    setPending(true);
    setError('');
    setNotice('');
    try {
      await saveAdminDiscoveryPolicy({ max_targets, concurrency, target_timeout, job_timeout, max_jobs,
        network_ports: Object.fromEntries(entries.map(([net, ports]) => [net, ports!.split(',').map(Number)])) });
      setNotice('Configuração da Descoberta guardada.');
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 401) expire();
      else {
        setError(errorMessage(failure));
        setUncertain(!(failure instanceof ApiError) || failure.status === 0 || failure.status >= 500);
      }
    } finally { setPending(false); }
  }

  return <form onSubmit={save}>
    <fieldset disabled={pending || uncertain}>
      <div><label htmlFor="discovery-networks">Redes autorizadas e portas TCP</label>
        <textarea id="discovery-networks" aria-describedby="discovery-networks-help" rows={4} maxLength={4096}
          value={networks} onChange={event => setNetworks(event.target.value)} />
        <p className="context-note" id="discovery-networks-help">Uma rede IPv4 privada por linha. Exemplo: 10.10.77.0/24 = 22, 443.</p></div>
      {limits.map(([key, label, min, max, step]) => <div key={key}><label htmlFor={'discovery-policy-' + key}>{label}</label>
        <input id={'discovery-policy-' + key} type="number" min={min} max={max} step={step} required
          value={settings[key] || ''} onChange={event => setSettings(current => ({ ...current, [key]: Number(event.target.value) }))}/>
      </div>)}
      <button className="button" type="submit">{pending ? 'A guardar…' : 'Guardar âmbito da Descoberta'}</button>
    </fieldset>
    {error && <ErrorNotice message={error} retry={uncertain ? refresh : undefined} />}
    {notice && <p role="status">{notice} <Link to="/discovery">Abrir Descoberta</Link></p>}
  </form>;
}
