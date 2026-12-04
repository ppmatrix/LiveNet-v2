import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useLocation, useSearchParams } from 'react-router';
import { useSession } from '../auth/SessionProvider';
import { getMonitoringScope, getOperations } from '../api/administration';
import { errorMessage } from '../api/client';
import { useRemote } from '../api/useRemote';
import { ErrorNotice, Loading } from '../components/Feedback';
import { DiscoveryPolicyPanel } from '../components/DiscoveryPolicyPanel';
import { formatDate } from '../components/ResourceState';

const discoveryStates = { READY:'Pronto', STARTING:'A iniciar', BLOCKED:'Bloqueado', UNKNOWN:'Por confirmar' };

export function AdministrationPage() {
  const { session } = useSession();
  const roles = session.user?.roles ?? [];
  const { hash } = useLocation();
  return <>
    <div className="page-heading"><h1>Administração</h1></div>
    {roles.includes('security_admin') ? <>
      <Operations canOpenResource={roles.includes('inventory_reader') || roles.includes('inventory_editor')} />
      {hash === '#monitoring-scope' && <MonitoringScope />}
      <DiscoveryPolicyPanel />
    </>
      : <ErrorNotice message="A consulta da administração exige o papel de administrador." />}
  </>;
}

function MonitoringScope() {
  const [params] = useSearchParams();
  const namespace = params.get('namespace');
  const section = useRef<HTMLElement>(null);
  const load = useCallback((signal: AbortSignal) => getMonitoringScope(namespace, signal), [namespace]);
  const { result, retry } = useRemote(load);
  useEffect(() => section.current?.scrollIntoView?.(), []);
  return <section ref={section} id="monitoring-scope" className="surface detail-panel">
    <h2>Âmbito de Monitoring</h2>
    <p>As redes e portas base são definidas na instalação e a saída do worker é limitada pela infraestrutura.
      O portal mostra a política do controlador e permite autorizar cada destino na ficha do recurso.</p>
    {result.status === 'loading' && <Loading label="A consultar redes e portas…" />}
    {result.status === 'error' && <ErrorNotice message={errorMessage(result.error)} retry={retry} />}
    {result.status === 'success' && <>
      {result.data.namespace && <p>Namespace {result.data.namespace}</p>}
      {result.data.paused && <p>Operações de rede pausadas.</p>}
      {result.data.binding ? <ul>{result.data.binding.networks.map(network =>
        <li key={network}><strong>{network}</strong> · TCP {result.data.binding?.ports.join(', ')}</li>)}</ul>
        : <p>Sem âmbito confirmado pelo controlador.</p>}
      <p>As regras de saída do worker são verificadas na instalação. Este ecrã é de leitura.</p>
    </>}
  </section>;
}

function Operations({canOpenResource}:{canOpenResource:boolean}) {
  const [page, setPage] = useState(1);
  const load = useCallback((signal:AbortSignal) => getOperations(page, signal), [page]);
  const { result, retry } = useRemote(load, 15_000);
  const data = result.status === 'success' ? result.data : null;
  const worker = data?.monitoring?.state;
  return <>
    {result.status === 'loading' && <Loading label="A consultar os serviços…" />}
    {result.status === 'error' && <ErrorNotice message={errorMessage(result.error)} retry={retry} />}
    {data && <>
      <section className="surface detail-panel monitoring-status" aria-labelledby="admin-services">
        <h2 id="admin-services">Serviços</h2>
        <dl className="admin-services">
          <div><dt>HTTPS {data.environment ?? ''}</dt><dd>{data.https === 'reachable' ? 'A responder' : 'Por confirmar'}</dd></div>
          <div><dt><Link to="/discovery">Discovery</Link></dt><dd>{discoveryStates[data.discovery.state]}</dd>
            <dd>Modo {data.discovery.mode ?? 'por confirmar'}</dd></div>
          <div><dt><Link to="/monitoring">Monitoring contínuo</Link></dt>
            <dd>{worker === 'leader_present' ? 'Ativo · liderança observada' : worker === 'inactive' ? 'Parado · sem liderança' : 'Por confirmar'}</dd>
            {data.monitoring?.network_paused && <dd>Operações de rede pausadas</dd>}</div>
        </dl>
        <p className="muted">Atualização automática a cada 15 s{data.monitoring?.observed_at ? ' · Monitoring observado em ' + formatDate(data.monitoring.observed_at) : ''}</p>
      </section>
      <section className="surface detail-panel monitoring-status" aria-labelledby="admin-environment">
        <h2 id="admin-environment">Ambiente</h2>
        <dl className="admin-services">
          <div><dt>Ambiente em execução</dt><dd>{data.environment ?? 'Por confirmar'}</dd></div>
          <div><dt>Versão publicada</dt><dd>{data.version ?? 'Sem versão publicada'}</dd></div>
        </dl>
      </section>
      <section className="surface detail-panel monitoring-status" aria-labelledby="admin-targets">
        <h2 id="admin-targets">Destinos autorizados de Monitoring</h2>
        <Link className="resource-link" to="/admin#monitoring-scope">Consultar âmbito por rede e portas</Link>
        {data.monitoring_targets === null ? <p>A lista de destinos autorizados não pôde ser confirmada.</p>
          : data.monitoring_targets.length === 0 ? <p>Sem destinos autorizados.</p>
          : <ul>{data.monitoring_targets.map(target => <li key={target.check_id}>
            <strong>{target.ipv4}:{target.port}</strong> · TCP · {target.namespace}
          </li>)}</ul>}
      </section>
      <section className="surface detail-panel" aria-labelledby="admin-checks">
        <h2 id="admin-checks">Configuração dos checks</h2>
        {data.checks === null ? <p>A configuração dos checks não pôde ser confirmada.</p>
          : <CheckConfiguration data={data.checks} setPage={setPage} canOpenResource={canOpenResource} />}
      </section>
    </>}
  </>;
}

type CheckPage = NonNullable<Awaited<ReturnType<typeof getOperations>>['checks']>;
function CheckConfiguration({data, setPage, canOpenResource}:{
  data:CheckPage; setPage:(page:number)=>void; canOpenResource:boolean;
}) {
  const { page } = data;
  if (data.total === 0) return <p>Sem checks configurados.</p>;
  return <>
    <div className="table-scroll"><table>
      <caption className="sr-only">Configuração dos checks</caption>
      <thead><tr><th>Recurso</th><th>Destino TCP</th><th>Configuração</th><th>Intervalo</th><th>Timeout</th></tr></thead>
      <tbody>{data.items.map(check => <tr key={check.id}>
        <td>{canOpenResource ? <Link className="resource-link" to={'/inventory/'+encodeURIComponent(check.resource_id)+'#disponibilidade'}>{check.resource_name}</Link> : check.resource_name}</td>
        <td>{check.ipv4}:{check.port}</td><td>{check.enabled ? 'Habilitado' : 'Desabilitado'}</td>
        <td>{check.interval_seconds} s</td><td>{check.timeout_ms} ms</td>
      </tr>)}</tbody>
    </table></div>
    <div className="pagination">
      <p>Página {page} · {data.total} checks</p>
      <div>
        <button className="button button-secondary" disabled={page <= 1} onClick={() => setPage(page - 1)}>Anterior</button>
        <button className="button button-secondary" disabled={page * data.per_page >= data.total} onClick={() => setPage(page + 1)}>Seguinte</button>
      </div>
    </div>
  </>;
}
