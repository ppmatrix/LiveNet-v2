import { useCallback } from 'react';
import { ApiError } from '../api/client';
import { getProxmoxMetrics } from '../api/inventory';
import { useRemote } from '../api/useRemote';
import { ErrorNotice, Loading } from './Feedback';
import { formatDate } from './ResourceState';

const powerLabels = { running: 'Em execução', stopped: 'Desligada', paused: 'Em pausa' };
const number = new Intl.NumberFormat('pt-PT', { maximumFractionDigits: 2 });

function gibibytes(bytes: number) {
  return number.format(bytes / 2 ** 30) + ' GiB';
}

export function ResourceProxmoxSection({ resourceId, compact = false }: { resourceId: string; compact?: boolean }) {
  const load = useCallback((signal: AbortSignal) => getProxmoxMetrics(resourceId, signal), [resourceId]);
  const { result, retry } = useRemote(load);
  if (result.status === 'success' && result.data.state === 'not_configured') return null;
  if (result.status === 'error' && result.error instanceof ApiError && [403, 404].includes(result.error.status)) return null;

  const data = result.status === 'success' ? result.data : null;
  const Heading = compact ? 'h3' : 'h2';
  return <section className={compact ? 'inventory-map-availability' : 'surface detail-panel'}>
    <Heading>Proxmox</Heading>
    {result.status === 'loading' && <Loading label="A recolher dados Proxmox…" />}
    {(result.status === 'error' || data?.state === 'unavailable') &&
      <ErrorNotice message="Dados Proxmox indisponíveis." retry={retry} />}
    {data?.state === 'available' && <>
      <p className="muted">{data.node} · VM QEMU {data.vmid}</p>
      <dl>
        <div><dt>Estado</dt><dd>{powerLabels[data.power_state]}</dd></div>
        <div><dt>CPU</dt><dd>{number.format(data.cpu_percent)} %</dd></div>
        <div><dt>Memória</dt><dd>{gibibytes(data.memory_bytes)} de {gibibytes(data.memory_limit_bytes)}</dd></div>
        <div><dt>Última recolha</dt><dd><time dateTime={data.observed_at}>{formatDate(data.observed_at)}</time></dd></div>
      </dl>
      <button className="button button-secondary button-small" type="button" onClick={retry}>Atualizar dados Proxmox</button>
    </>}
  </section>;
}
