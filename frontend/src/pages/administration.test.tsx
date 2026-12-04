import { act, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { failure, json, mockHttp, resource, user } from '../test/http';
import type { Handler } from '../test/http';
import userEvent from '@testing-library/user-event';
import { renderApp } from '../test/renderApp';

const stamp = '2026-11-26T12:34:48Z';
const target = { check_id: 'eceng', namespace: 'lab', ipv4: '10.10.77.160', port: 443 };
const operations = {
  environment: 'DEV', version: '711b41d', https: 'reachable',
  discovery: { mode: 'controlled', state: 'READY' },
  monitoring: { state: 'leader_present', network_paused: false, observed_at: stamp },
  monitoring_targets: [target],
  checks: { total: 1, page: 1, per_page: 20, items: [{
    id: target.check_id, resource_id: resource.id, resource_name: resource.display_name, ipv4: target.ipv4,
    port: target.port, interval_seconds: 60, timeout_ms: 3000, enabled: true,
  }] },
};
function http(roles:string[], load:Handler) {
  return mockHttp((url, options) => {
    if (url.pathname.endsWith('/auth/me')) return json({ user: { ...user, roles } });
    if (url.pathname.endsWith('/auth/csrf')) return json({ csrf_token: 'admin-csrf' });
    if (url.pathname.endsWith('/admin/discovery-policy') && options.method !== 'PUT') {
      return json({editable:true,policy:{networks:['10.10.77.160/32'],ports:[443],
        max_targets:1,concurrency:1,max_jobs:1,target_timeout:3,job_timeout:15}});
    }
    return load(url, options);
  });
}

afterEach(() => vi.useRealTimers());

describe('Administração', () => {
  it('mostra serviços, ambiente, destinos e a configuração vinda da API de Monitoring', async () => {
    http(['security_admin', 'inventory_reader', 'monitoring_reader'], url => {
      expect(url.pathname).toBe('/api/v1/admin/operations');
      return json(operations);
    });
    renderApp('/admin');
    expect(await screen.findByText('Ativo · liderança observada')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Administração' })).toHaveAttribute('href', '/admin');
    const services = within(screen.getByRole('region', { name: 'Serviços' }));
    for (const label of ['HTTPS DEV', 'A responder', 'Pronto', 'Modo controlled']) {
      expect(services.getByText(label)).toBeInTheDocument();
    }
    expect(screen.getByText('711b41d')).toBeInTheDocument();
    expect(within(screen.getByRole('region', { name: 'Destinos autorizados de Monitoring' }))
      .getByText('10.10.77.160:443')).toBeInTheDocument();
    const table = within(await screen.findByRole('table', { name: 'Configuração dos checks' }));
    expect(table.getByRole('link', { name: resource.display_name }))
      .toHaveAttribute('href', '/inventory/' + resource.id + '#disponibilidade');
    expect(table.getByRole('cell', { name: 'Habilitado' })).toBeInTheDocument();
    expect(table.getByRole('cell', { name: '60 s' })).toBeInTheDocument();
    expect(table.getByRole('cell', { name: '3000 ms' })).toBeInTheDocument();
  });

  it('mostra o limite de Monitoring em leitura numa ligação direta por namespace', async () => {
    http(['security_admin'], (url, options) => {
      expect(options.method ?? 'GET').toBe('GET');
      if (url.pathname.endsWith('/admin/monitoring-scope')) {
        expect(url.searchParams.get('namespace')).toBe('lab');
        return json({namespace:'lab',binding:{networks:['10.42.0.0/24'],ports:[22,443]},paused:false});
      }
      return json(operations);
    });
    renderApp('/admin?namespace=lab#monitoring-scope');
    const heading=await screen.findByRole('heading',{name:'Âmbito de Monitoring'});
    const panel=within(heading.closest('section')!);
    expect(await panel.findByText('10.42.0.0/24')).toBeVisible();
    expect(panel.getByText(/TCP 22, 443/)).toBeVisible();
    expect(panel.getByText(/Este ecrã é de leitura/)).toBeVisible();
    expect(panel.queryByRole('button',{name:/Guardar/})).not.toBeInTheDocument();
  });

  it('apresenta os pares efetivos de Monitoring sem cruzar redes e portas', async () => {
    http(['security_admin'], url => url.pathname.endsWith('/admin/monitoring-scope')
      ? json({namespace:'staging',binding:{networks:['10.10.77.160/32'],ports:[443]},
        network_ports:{'10.10.77.0/24':[22],'10.10.77.160/32':[443]},paused:false})
      : json(operations));
    renderApp('/admin?namespace=staging#monitoring-scope');
    const heading=await screen.findByRole('heading',{name:'Âmbito de Monitoring'});
    const panel=within(heading.closest('section')!);
    expect((await panel.findByText('10.10.77.0/24')).closest('li')).toHaveTextContent('TCP 22');
    expect(panel.getByText('10.10.77.160/32').closest('li')).toHaveTextContent('TCP 443');
    expect(panel.queryByText(/22, 443/)).not.toBeInTheDocument();
  });

  it('guarda a política da rede e os limites pela API administrativa', async () => {
    http(['security_admin'], (url, options) => {
      if (url.pathname.endsWith('/admin/discovery-policy')) {
        expect(options.method).toBe('PUT');
        expect(options.headers).toMatchObject({'X-CSRF-Token':'admin-csrf'});
        const data = JSON.parse(String(options.body));
        expect(data.network_ports).toEqual({'10.10.77.0/24':[22,443], '10.10.78.0/24':[80]});
        expect(data.max_targets).toBe(254);
        return json({editable:true,policy:{...data,networks:Object.keys(data.network_ports),ports:[22,80,443]}});
      }
      return json(operations);
    });
    renderApp('/admin');
    const network = await screen.findByLabelText('Redes autorizadas e portas TCP');
    await userEvent.clear(network);
    await userEvent.type(network,'10.10.77.0/24 = 22, 443{enter}10.10.78.0/24 = 80');
    const targets = screen.getByLabelText('Alvos por execução');
    await userEvent.clear(targets);
    await userEvent.type(targets,'254');
    await userEvent.click(screen.getByRole('button',{name:'Guardar âmbito da Descoberta'}));
    expect(await screen.findByText('Configuração da Descoberta guardada.')).toBeVisible();
  });

  it('mantém as permissões da API existente e recusa a página a quem não é administrador', async () => {
    const load = vi.fn(() => json(operations));
    http(['inventory_reader', 'monitoring_reader'], load);
    const view = renderApp('/admin');
    expect(await screen.findByRole('alert')).toHaveTextContent('exige o papel de administrador');
    expect(screen.queryByRole('link', { name: 'Administração' })).not.toBeInTheDocument();
    expect(load).not.toHaveBeenCalled();
    view.unmount();

    http(['security_admin'], url => {
      expect(url.pathname).toBe('/api/v1/admin/operations');
      return json(operations);
    });
    renderApp('/admin');
    expect(await screen.findByText('Ativo · liderança observada')).toBeInTheDocument();
    const table = within(await screen.findByRole('table', { name: 'Configuração dos checks' }));
    expect(table.getByText(resource.display_name)).toBeInTheDocument();
    expect(table.queryByRole('link')).not.toBeInTheDocument();
  });

  it('atualiza a cada 15 segundos, apresenta falhas sem manter estados antigos e para ao sair', async () => {
    vi.useFakeTimers();
    let reads = 0;
    http(['security_admin'], () => {
      switch (++reads) {
        case 1: return json({ ...operations, discovery: { mode: 'legacy', state: 'READY' },
          monitoring: { ...operations.monitoring, state: 'inactive' }, monitoring_targets: [] });
        case 2: return failure(503, 'unavailable');
        default: return json({ ...operations, environment: null, version: null, https: 'unknown',
          discovery: { mode: null, state: 'UNKNOWN' }, monitoring: null, monitoring_targets: null, checks: null });
      }
    });
    const view = renderApp('/admin');
    const tick = (ms:number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
    await tick(0);
    expect(screen.getByText('Parado · sem liderança')).toBeInTheDocument();
    expect(screen.getByText('Modo legacy')).toBeInTheDocument();
    expect(screen.getByText('Sem destinos autorizados.')).toBeInTheDocument();
    await tick(15_000);
    expect(screen.getByRole('alert')).toBeInTheDocument();
    expect(screen.queryByText('Parado · sem liderança')).not.toBeInTheDocument();
    await tick(15_000);
    expect(screen.getByText('Modo por confirmar')).toBeInTheDocument();
    expect(screen.getByText('A lista de destinos autorizados não pôde ser confirmada.')).toBeInTheDocument();
    expect(screen.getByText('Sem versão publicada')).toBeInTheDocument();
    expect(reads).toBe(3);
    view.unmount();
    await tick(15_000);
    expect(reads).toBe(3);
  });
});
