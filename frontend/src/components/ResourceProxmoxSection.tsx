import { Icon } from './Icon';
import { useCallback } from 'react';
import { ApiError } from '../api/client';
import { getProxmoxMetrics } from '../api/inventory';
import { useRemote } from '../api/useRemote';
import { ErrorNotice, Loading } from './Feedback';
import { formatDate } from './ResourceState';

const powerLabels = { running: 'Running', stopped: 'Stopped', paused: 'Paused' };
const number = new Intl.NumberFormat('en-GB', { maximumFractionDigits: 2 });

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
    {result.status === 'loading' && <Loading label="Loading Proxmox data…" />}
    {(result.status === 'error' || data?.state === 'unavailable') &&
      <ErrorNotice message="Proxmox data is unavailable." retry={retry} />}
    {data?.state === 'available' && <>
      <p className="muted">{data.node} · QEMU VM {data.vmid}</p>
      <dl>
        <div><dt>Status</dt><dd>{powerLabels[data.power_state]}</dd></div>
        <div><dt>CPU</dt><dd>{number.format(data.cpu_percent)} %</dd></div>
        <div><dt>Memory</dt><dd>{gibibytes(data.memory_bytes)} of {gibibytes(data.memory_limit_bytes)}</dd></div>
        <div><dt>Last update</dt><dd><time dateTime={data.observed_at}>{formatDate(data.observed_at)}</time></dd></div>
      </dl>
      <button className="button button-secondary button-small" type="button" onClick={retry}><Icon name="refresh" /> Refresh Proxmox data</button>
    </>}
  </section>;
}
