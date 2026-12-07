import { act, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { emptyDiscoveryHistory, failure, json, mockHttp, page, resource, user } from '../test/http';
import type { InventoryMapData } from '../api/inventory';
import type { Check, ResourceAvailability } from '../api/monitoring';
import { renderApp } from '../test/renderApp';

const eceng = { ...resource, display_name: 'ecEng', resource_type: 'container', manual_power: 'off' as const };
const host = { ...resource, id: '272b1a76-a172-4314-a4fe-eef7b706bff3', display_name: 'Alojador de teste' };
const check: Check = {
  id: 'check-test', resource_id: eceng.id, identifier_id: 'identifier-test', namespace: 'test',
  ipv4: '192.0.2.1', port: 443, interval_seconds: 60, timeout_ms: 3000, row_version: 1, revision: 1,
  enabled: true, operational_condition: 'ready', confirmed_state: 'up', effective_state: 'up', freshness: 'fresh',
  last_observation_at: '2026-12-01T10:00:00Z', last_result: { completed_at: '2026-12-01T10:00:01Z' },
};
const vm = { ...host, display_name: 'eceng-final', resource_type: 'virtual_machine' };
const pve = { ...resource, id: '272b1a76-a172-4314-a4fe-eef7b706bff4',
  display_name: 'pve02', resource_type: 'physical_host' };
const metrics = {
  state: 'available', power_state: 'running', node: 'pve02', vmid: 108, cpu_percent: 12.5,
  memory_bytes: 2 ** 30, memory_limit_bytes: 2 ** 32, observed_at: '2026-12-01T10:00:02Z',
};
const inventory = '/api/v1/inventory/resources';

const pve01 = { ...pve, id: '272b1a76-a172-4314-a4fe-eef7b706bff5', display_name: 'pve01' };
const cloudflare = { ...vm, id: '272b1a76-a172-4314-a4fe-eef7b706bff6', display_name: 'cloudflare' };
const focusedEceng = '/inventory/map?resource=' + eceng.id;
const completeMap: InventoryMapData = {
  resources: [pve01, cloudflare, pve, vm, eceng],
  edges: [{ parent_id: pve01.id, child_id: cloudflare.id, relation_type: 'hosts' as const }, { parent_id: pve.id, child_id: vm.id, relation_type: 'hosts' as const },
    { parent_id: vm.id, child_id: eceng.id, relation_type: 'hosts' as const }],
};

const network = { ...resource, id: 'net-fixture', display_name: 'ppmatrix', resource_type: 'network' };
const cluster = { ...resource, id: 'cluster-fixture', display_name: 'Proxmox', resource_type: 'cluster' };
const tensor = { ...pve, id: 'tensor-fixture', display_name: 'TensorCore' };
const windows = { ...pve, id: 'windows-fixture', display_name: 'PC Windows' };
const nas = { ...resource, id: 'nas-fixture', display_name: 'NAS Synology', resource_type: 'storage_device' };
const progbox = { ...vm, id: 'progbox-fixture', display_name: 'progbox' };
const laboratory: InventoryMapData = {
  resources: [progbox, network, cluster, tensor, windows, nas, ...completeMap.resources],
  edges: [
    ...[cluster, tensor, windows, nas].map(child => ({
      parent_id: network.id, child_id: child.id, relation_type: 'connected_to' as const,
    })),
    ...[pve01, pve].map(child => ({
      parent_id: cluster.id, child_id: child.id, relation_type: 'member_of' as const,
    })),
    ...completeMap.edges,
  ],
};

function setup({ canMonitor = true, readCheck = check, hostsError = false, overview = completeMap,
  failMetrics = false, nodeStates = [], resourceDetail }: {
  canMonitor?: boolean; readCheck?: Check; hostsError?: boolean; overview?: InventoryMapData;
  failMetrics?: boolean; nodeStates?: { resource_id: string; state: ResourceAvailability }[];
  resourceDetail?: (id: string) => Response | Promise<Response> | undefined;
} = {}) {
  return mockHttp((url, options) => {
    expect(options.method ?? 'GET').toBe('GET');
    if (url.pathname.endsWith('/auth/me')) return json({ user: { ...user,
      roles: ['inventory_reader', ...(canMonitor ? ['monitoring_reader'] : [])] } });
    if (url.pathname.endsWith('/auth/csrf')) return json({ csrf_token: 'map-test-csrf' });
    if (url.pathname === inventory) return json(page([eceng]));
    if (url.pathname === '/api/v1/inventory/map') return hostsError
      ? failure(500, 'internal_error') : json(overview);
    const id = url.pathname.startsWith(inventory + '/') ? url.pathname.slice(inventory.length + 1) : '';
    if (id && !id.includes('/')) {
      const detail = resourceDetail?.(id);
      if (detail) return detail;
    }
    if (url.pathname === inventory + '/' + cloudflare.id) return json(cloudflare);
    if (url.pathname === inventory + '/' + eceng.id) return json(eceng);
    if (url.pathname === inventory + '/' + host.id) return json({ ...resource, ...(overview.resources.find(item => item.id === host.id) ?? vm) });
    if (url.pathname === inventory + '/' + pve.id) return json(pve);
    if (url.pathname === inventory + '/' + progbox.id) return json(progbox);
    if (url.pathname === inventory + '/' + cloudflare.id + '/proxmox') return json({ state: 'not_configured' });
    if (url.pathname === inventory + '/' + vm.id + '/proxmox') return json(failMetrics
      ? { state: 'unavailable' } : metrics);
    if (url.pathname.endsWith('/monitoring/resource-availability')) {
      expect(canMonitor).toBe(true);
      return json({ items: nodeStates });
    }
    if (url.pathname.endsWith('/monitoring/checks')) {
      expect(canMonitor).toBe(true);
      const items = url.pathname.includes(eceng.id) ? [readCheck] : [];
      return json({ items, total: items.length, page: 1, per_page: 20 });
    }
    if (url.pathname.endsWith('/history')) return emptyDiscoveryHistory(url);
    if (url.pathname.endsWith('/identifiers')) return json({ ...page([]), resource_row_version: 1 });
    throw new Error('Pedido inesperado: ' + url.pathname);
  });
}

describe('Mapa do Inventário', () => {
  it.each([['service', 'TensorCore Control Center'], ['container', 'FaceID']] as const)(
    'mostra %s ligado à rede uma só vez, sob o host', async (kind, name) => {
      const application = { ...resource, id: 'hosted-fixture', display_name: name, resource_type: kind };
      setup({ canMonitor: false, overview: {
        resources: [network, tensor, application],
        edges: [
          { parent_id: network.id, child_id: application.id, relation_type: 'connected_to' },
          { parent_id: network.id, child_id: tensor.id, relation_type: 'connected_to' },
          { parent_id: tensor.id, child_id: application.id, relation_type: 'hosts' },
        ],
      } });
      renderApp('/inventory/map');
      const tree = await screen.findByRole('region', { name: 'Inventory relationships' });
      const lan = await within(tree).findByRole('list', { name: 'Relationships for ppmatrix' });
      expect(within(lan).queryByRole('button', { name: application.display_name })).toBeNull();
      await userEvent.click(within(lan).getByRole('button', { name: 'Expand TensorCore' }));
      const children = within(lan).getByRole('list', { name: 'Relationships for TensorCore' });
      expect(within(children).getByRole('button', { name: application.display_name })).toHaveTextContent('Hosted');
      expect(within(tree).getAllByRole('button', { name: application.display_name })).toHaveLength(1);
    });

  it('mostra o ecEng sem alojamento confirmado na vista focada', async () => {
    setup({ overview: { resources: [], edges: [] } });
    renderApp(focusedEceng);
    expect(await screen.findByText('No relationships on the map.')).toBeVisible();
    expect(await screen.findByText('TCP 192.0.2.1:443')).toBeVisible();
    expect(screen.getByText('Available')).toHaveAttribute('data-tone', 'up');
    expect(screen.getByText('Current')).toBeVisible();
    expect(document.querySelector('time')).toHaveAttribute('datetime', check.last_result?.completed_at);
  });

  it('expande por teclado sem selecionar e mantém a ficha acessível sem Monitoring', async () => {
    const http = setup({ canMonitor: false, overview: {
      resources: [host, eceng], edges: [{ parent_id: host.id, child_id: eceng.id, relation_type: 'hosts' as const }],
    } });
    renderApp(focusedEceng);
    const graph = await screen.findByRole('region', { name: 'Inventory relationships' });
    const toggle = await within(graph).findByRole('button', { name: 'Collapse Alojador de teste' });
    const detail = screen.getByRole('region', { name: 'ecEng' });
    const keyboard = userEvent.setup();
    screen.getByRole('link', { name: 'View full map' }).focus();
    await keyboard.tab();
    expect(screen.getByRole('button', { name: 'Expand all' })).toHaveFocus();
    await keyboard.tab();
    expect(screen.getByRole('button', { name: 'Collapse all' })).toHaveFocus();
    await keyboard.tab();
    expect(toggle).toHaveFocus();
    await keyboard.keyboard(' ');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(within(graph).queryByRole('button', { name: /^ecEng/ })).not.toBeInTheDocument();
    expect(within(detail).getByRole('link', { name: 'View details' })).toBeVisible();
    await keyboard.keyboard('{Enter}');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    await keyboard.tab();
    const hostButton = within(graph).getByRole('button', { name: /^Alojador de teste/ });
    expect(hostButton).toHaveFocus();
    await keyboard.keyboard('{Enter}');
    expect(hostButton).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('heading', { name: 'Availability' })).not.toBeInTheDocument();
    await keyboard.click(screen.getByRole('link', { name: 'View details' }));
    expect(await screen.findByRole('heading', { name: host.display_name, level: 1 })).toBeVisible();
    expect(http.mock.calls.some(([url]) => String(url).includes('/monitoring/'))).toBe(false);
  });

  it('mostra um resultado desatualizado sem o apresentar como disponibilidade atual', async () => {
    setup({ readCheck: { ...check, effective_state: 'stale', freshness: 'stale' } });
    renderApp(focusedEceng);
    expect((await screen.findAllByText('Stale')).length).toBe(2);
    expect(screen.getByText('Stale', { selector: '.availability-indicator' })).toHaveAttribute('data-tone', 'neutral');
    expect(screen.getByText('Confirmed status')).toBeVisible();
  });

  it('mostra o círculo vermelho perante indisponibilidade confirmada e recente', async () => {
    setup({ readCheck: { ...check, effective_state: 'down', confirmed_state: 'down' } });
    renderApp(focusedEceng);
    expect(await screen.findByText('Unavailable')).toHaveAttribute('data-tone', 'down');
  });

  it('mostra o círculo cinzento num recurso sem checks', async () => {
    setup();
    renderApp('/inventory/map?resource=' + pve.id);
    const panel = await screen.findByRole('region', { name: 'pve02' });
    expect(await within(panel).findByText('No checks configured.')).toHaveAttribute('data-tone', 'neutral');
  });

  it.each([
    ['up', 'Available', 'up'],
    ['down', 'Unavailable', 'down'],
    ['unknown', 'Unconfirmed', 'neutral'],
    [undefined, 'No checks configured.', 'neutral'],
  ] as const)('mostra o estado %s no nó não selecionado com uma única consulta em lote', async (state, label, tone) => {
    const http = setup({ nodeStates: state ? [{ resource_id: eceng.id, state }] : [] });
    renderApp('/inventory/map');
    const graph = await screen.findByRole('region', { name: 'Inventory relationships' });
    await userEvent.click(await within(graph).findByRole('button', { name: 'Expand eceng-final' }));
    const node = await within(graph).findByRole('button', { name: 'ecEng' });
    expect(node).toHaveAttribute('aria-pressed', 'false');
    expect(node).toHaveAccessibleDescription(expect.stringContaining(label));
    expect(within(node).getByText(label)).toHaveAttribute('data-tone', tone);
    const urls = http.mock.calls.map(([url]) => String(url));
    expect(urls.filter(url => url.includes('/monitoring/resource-availability'))).toHaveLength(1);
    expect(urls.some(url => url.includes(eceng.id + '/monitoring/checks'))).toBe(false);
  });

  it('mostra a ausência de resultados', async () => {
    setup({ readCheck: { ...check, freshness: 'never_observed', confirmed_state: 'unknown', effective_state: 'unknown',
      last_observation_at: null, last_result: null } });
    renderApp(focusedEceng);
    expect(await screen.findByText('No valid observation')).toBeVisible();
    expect(screen.getAllByText('No results')).toHaveLength(2);
    expect(document.querySelector('time')).toBeNull();
  });

  it('distingue uma falha da consulta da inexistência de relação', async () => {
    setup({ hostsError: true });
    renderApp(focusedEceng);
    expect(await screen.findByText('Could not load relationships.')).toBeVisible();
    expect(screen.queryByText('No relationships on the map.')).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'View details' })).toBeVisible();
  });

  it('apresenta uma visão geral vazia quando não há relações visíveis', async () => {
    setup({ overview: { resources: [], edges: [] } });
    renderApp('/inventory/map');
    expect(await screen.findByRole('heading', { name: 'No resources on the map' })).toBeVisible();
  });

  it('abre os dois ramos pelo Inventário e permite regressar de um mapa focado', async () => {
    setup({ readCheck: { ...check, ipv4: '10.10.77.160' } });
    renderApp('/inventory');
    await screen.findByRole('heading', { name: 'Inventory' });
    await userEvent.click(within(screen.getByRole('main')).getByRole('link', { name: 'Map' }));
    await userEvent.click(await screen.findByRole('button', { name: /cloudflare/ }));
    expect(screen.getByRole('link', { name: 'View details' }))
      .toHaveAttribute('href', '/inventory/' + cloudflare.id);
    expect(screen.getByRole('button', { name: /^pve01/ })).toBeVisible();
    await userEvent.click(screen.getByRole('button', { name: /^eceng-final/ }));
    expect(await screen.findByText('12.5 %')).toBeVisible();
    await userEvent.click(screen.getByRole('button', { name: 'Expand eceng-final' }));
    await userEvent.click(screen.getByRole('button', { name: /^ecEng/ }));
    expect(await screen.findByText('TCP 10.10.77.160:443')).toBeVisible();
    expect(screen.getByRole('button', { name: /^pve02/ })).toBeVisible();
  });

  it('mantém os ramos ao alternar entre o Mapa e a lista', async () => {
    setup({ canMonitor: false });
    renderApp('/inventory/map');
    await screen.findByRole('heading', { name: 'Inventory Map' });
    const main = within(screen.getByRole('main'));
    const sidebar = within(screen.getByRole('navigation', { name: 'Main navigation' }));
    const navigation = sidebar.getByRole('link', { name: 'Map' });
    const actor = userEvent.setup();
    await actor.click(await main.findByRole('button', { name: 'Collapse pve01' }));
    expect(navigation).toHaveAttribute('aria-current', 'page');
    await actor.click(main.getByRole('link', { name: 'Inventory' }));
    await main.findByRole('heading', { name: 'Inventory' });
    await actor.click(main.getByRole('link', { name: 'Map' }));
    expect(await main.findByRole('button', { name: 'Expand pve01' })).toBeVisible();
    expect(main.queryByRole('button', { name: 'cloudflare' })).not.toBeInTheDocument();
    expect(main.getByRole('button', { name: 'eceng-final' })).toBeVisible();
  });

  it('seleciona cloudflare por ligação direta e regressa ao mapa completo', async () => {
    setup();
    renderApp('/inventory/map?resource=' + cloudflare.id);
    await screen.findByRole('button', { name: 'Collapse pve01' });
    expect(screen.getByRole('button', { name: /^cloudflare/ })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('button', { name: /^eceng-final/ })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('link', { name: 'View full map' }));
    expect(await screen.findByRole('button', { name: /^eceng-final/ })).toBeVisible();
    expect(screen.getByRole('button', { name: /cloudflare/ })).toBeVisible();
  });

  it('navega pela cadeia pve02 → eceng-final → ecEng e mostra as métricas da VM', async () => {
    setup({ readCheck: { ...check, ipv4: '10.10.77.160' } });
    renderApp(focusedEceng);
    const graph = await screen.findByRole('region', { name: 'Inventory relationships' });
    await within(graph).findByRole('button', { name: 'Collapse pve02' });
    expect([...graph.querySelectorAll('button strong')].map(label => label.textContent))
      .toEqual(['pve02', 'eceng-final', 'ecEng']);
    expect(within(graph).getAllByText(/^Hosted/)).toHaveLength(2);
    expect(await screen.findByText('TCP 10.10.77.160:443')).toBeVisible();

    for (const [label, target] of [
      ['pve02', pve], ['eceng-final', vm], ['^ecEng', eceng],
    ] as const) {
      const currentGraph = await screen.findByRole('region', { name: 'Inventory relationships' });
      await userEvent.click(await within(currentGraph).findByRole('button', { name: new RegExp('^' + label.replace(/^\^/, '')) }));
      const link = screen.getByRole('link', { name: 'View details' });
      expect(link).toHaveAttribute('href', '/inventory/' + target.id);
      if (target === vm) expect(await screen.findByText('Running')).toBeVisible();
      await userEvent.click(link);
      expect(await screen.findByRole('heading', { name: target.display_name, level: 1 })).toBeVisible();
      if (target === vm) {
        expect(await screen.findByText('Running')).toBeVisible();
        expect(screen.getByText('12.5 %')).toBeVisible();
        expect(screen.getByText('1 GiB of 4 GiB')).toBeVisible();
        expect(document.querySelector('time')).toHaveAttribute('datetime', metrics.observed_at);
      }
      if (target !== eceng) {
        await userEvent.click(screen.getByRole('link', { name: /back to Inventory/i }));
        await userEvent.click(within(screen.getByRole('main')).getByRole('link', { name: 'Map' }));
        if (target === vm) await userEvent.click(await screen.findByRole('button', { name: 'Expand eceng-final' }));
      }
    }
  });

  it('apresenta falha de recolha sem indicar VM desligada', async () => {
    setup({ failMetrics: true });
    renderApp('/inventory/' + vm.id);
    expect(await screen.findByText('Proxmox data is unavailable.')).toBeVisible();
    expect(screen.queryByText('Stopped')).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: vm.display_name, level: 1 })).toBeVisible();
  });


  it('distingue rede, cluster e alojamento, com o PC Windows separado da progbox', async () => {
    setup({ overview: laboratory, canMonitor: false });
    renderApp('/inventory/map');
    const graph = await screen.findByRole('region', { name: 'Inventory relationships' });
    expect(within(graph).getByRole('button', { name: /^ppmatrix/ })).toHaveAttribute('aria-pressed', 'true');
    const lan = within(graph).getByRole('list', { name: 'Relationships for ppmatrix' });
    expect(within(lan).getAllByText('Connected to network')).toHaveLength(4);
    await userEvent.click(within(lan).getByRole('button', { name: 'Expand Proxmox' }));
    const nodes = within(lan).getByRole('list', { name: 'Relationships for Proxmox' });
    expect(within(nodes).getAllByText('Cluster member')).toHaveLength(2);
    await userEvent.click(within(nodes).getByRole('button', { name: 'Expand pve01' }));
    const hosted = within(nodes).getByRole('button', { name: 'cloudflare' });
    expect(within(hosted).getByText('Hosted')).toBeVisible();

    await userEvent.click(within(lan).getByRole('button', { name: /^PC Windows/ }));
    expect(screen.getByRole('link', { name: 'View details' }))
      .toHaveAttribute('href', '/inventory/' + windows.id);
    expect(within(lan).queryByRole('button', { name: /^progbox/ })).not.toBeInTheDocument();
    await userEvent.click(within(graph).getByText('Resources without relationships'));
    await userEvent.click(within(graph).getByRole('button', { name: /^progbox/ }));
    expect(screen.getByRole('link', { name: 'View details' }))
      .toHaveAttribute('href', '/inventory/' + progbox.id);
  });

  it('reutiliza a confirmação Windows da ficha e consulta o alias apenas para o nó selecionado', async () => {
    const preference = 'livenet.windows-ssh-launcher';
    const platform = vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue('Mozilla/5.0 (Windows NT 10.0)');
    const http = setup({ overview: laboratory, canMonitor: false, resourceDetail: id => {
      if (id === progbox.id) return json({ ...progbox, ssh_alias: 'progbox' });
      if (id === network.id) return json(network);
      if (id === tensor.id) return json({ ...tensor, ssh_alias: 'tensor-admin' });
      if (id === windows.id) return json(windows);
    } });
    localStorage.removeItem(preference);
    try {
      const interaction = userEvent.setup();
      renderApp('/inventory/' + progbox.id);
      expect(await screen.findByRole('button', { name: 'Copy command' })).toBeVisible();
      expect(screen.queryByRole('link', { name: 'Open SSH' })).not.toBeInTheDocument();
      await interaction.click(screen.getByText('Windows SSH launcher'));
      await interaction.click(screen.getByRole('checkbox', { name: 'I have installed the launcher on this computer.' }));
      await interaction.click(screen.getByRole('link', { name: /back to Inventory/i }));
      http.mockClear();
      await interaction.click(within(screen.getByRole('main')).getByRole('link', { name: 'Map' }));
      const graph = await screen.findByRole('region', { name: 'Inventory relationships' });
      const detailRequests = () => http.mock.calls.map(([url]) => new URL(String(url)).pathname)
        .filter(path => path.startsWith(inventory + '/') && !path.slice(inventory.length + 1).includes('/'));
      expect(detailRequests()).toEqual([inventory + '/' + network.id]);
      await interaction.click(within(graph).getByText('Resources without relationships'));
      await interaction.click(within(graph).getByRole('button', { name: 'progbox' }));
      const panel = screen.getByRole('region', { name: 'progbox' });
      await interaction.click(await within(panel).findByRole('button', { name: 'Copy command' }));
      expect(await navigator.clipboard.readText()).toBe('ssh progbox');
      expect(within(panel).getByRole('link', { name: 'Open SSH' })).toHaveAttribute('href', 'livenet-ssh:progbox');
      expect(detailRequests()).toEqual([inventory + '/' + network.id, inventory + '/' + progbox.id]);

      await interaction.click(within(graph).getByRole('button', { name: 'TensorCore' }));
      const tensorPanel = screen.getByRole('region', { name: 'TensorCore' });
      await interaction.click(await within(tensorPanel).findByRole('button', { name: 'Copy command' }));
      expect(await navigator.clipboard.readText()).toBe('ssh tensor-admin');
      expect(within(tensorPanel).getByRole('link', { name: 'Open SSH' })).toHaveAttribute('href', 'livenet-ssh:tensor-admin');

      await interaction.click(within(graph).getByRole('button', { name: 'PC Windows' }));
      expect(screen.queryByRole('button', { name: 'Copy command' })).not.toBeInTheDocument();
      expect(screen.queryByRole('link', { name: 'Open SSH' })).not.toBeInTheDocument();
      expect(detailRequests()).toEqual([network, progbox, tensor, windows].map(item => inventory + '/' + item.id));
    } finally {
      localStorage.removeItem(preference);
      platform.mockRestore();
    }
  });

  it('descarta uma resposta atrasada quando o recurso selecionado recusa a leitura da ficha', async () => {
    let finishProgbox!: (response: Response) => void;
    const pending = new Promise<Response>(resolve => { finishProgbox = resolve; });
    const http = setup({ overview: laboratory, canMonitor: false, resourceDetail: id => {
      if (id === progbox.id) return pending;
      if (id === windows.id) return failure(403, 'forbidden');
    } });
    renderApp('/inventory/map');
    const graph = await screen.findByRole('region', { name: 'Inventory relationships' });
    await userEvent.click(within(graph).getByText('Resources without relationships'));
    await userEvent.click(within(graph).getByRole('button', { name: 'progbox' }));
    const request = http.mock.calls.find(([url]) => new URL(String(url)).pathname === inventory + '/' + progbox.id);
    expect(request?.[1]?.signal?.aborted).toBe(false);
    await userEvent.click(within(graph).getByRole('button', { name: 'PC Windows' }));
    expect(request?.[1]?.signal?.aborted).toBe(true);
    await act(async () => finishProgbox(json({ ...progbox, ssh_alias: 'progbox' })));
    const panel = screen.getByRole('region', { name: 'PC Windows' });
    expect(within(panel).getByRole('link', { name: 'View details' })).toBeVisible();
    expect(within(panel).queryByRole('button', { name: 'Copy command' })).not.toBeInTheDocument();
    expect(within(panel).queryByRole('link', { name: 'Open SSH' })).not.toBeInTheDocument();
  });

  it('a ligação direta expande da rede até ecEng e volta à visão geral', async () => {
    setup({ overview: laboratory, readCheck: { ...check, ipv4: '10.10.77.160' } });
    renderApp(focusedEceng);
    const graph = await screen.findByRole('region', { name: 'Inventory relationships' });
    for (const resource of ['ppmatrix', 'Proxmox', 'pve02', 'eceng-final']) {
      expect(await within(graph).findByRole('button', { name: 'Collapse ' + resource }))
        .toHaveAttribute('aria-expanded', 'true');
    }
    expect(within(graph).getByRole('button', { name: /^ecEng/ })).toHaveAttribute('aria-pressed', 'true');
    for (const [name, label, type] of [
      ['ppmatrix', 'Network', 'network'],
      ['Proxmox', 'Cluster', 'cluster'],
      ['pve02', 'Physical host', 'physical_host'],
      ['eceng-final', 'Virtual machine', 'virtual_machine'],
      ['ecEng', 'Container', 'container'],
    ] as const) {
      const node = within(graph).getByRole('button', { name });
      expect(within(node).getByText(label)).toHaveClass('resource-kind');
      expect(within(node).getByText(label)).toHaveAttribute('data-kind', type);
    }
    expect(await screen.findByText('TCP 10.10.77.160:443')).toBeVisible();
    await userEvent.click(screen.getByRole('link', { name: 'View full map' }));
    expect(await screen.findByRole('button', { name: /^PC Windows/ })).toBeVisible();
  });

});

it('restores partial and collapsed trees after remounts, including a renamed branch', async () => {
  const overview = { ...laboratory };
  setup({ overview, canMonitor: false });
  const actor = userEvent.setup();
  const first = renderApp('/inventory/map');
  await actor.click(await screen.findByRole('button', { name: 'Expand all' }));
  await actor.click(screen.getByRole('button', { name: 'Collapse Proxmox' }));
  expect(screen.getByRole('button', { name: 'Collapse ppmatrix' })).toBeVisible();
  expect(screen.queryByRole('button', { name: 'pve02' })).not.toBeInTheDocument();
  first.unmount();

  overview.resources = [...overview.resources].reverse().map(resource => resource.id === cluster.id
    ? { ...resource, display_name: 'Renamed cluster' } : resource);
  const reopened = renderApp('/inventory/map');
  expect(await screen.findByRole('button', { name: 'Expand Renamed cluster' })).toBeVisible();
  expect(screen.getByRole('button', { name: 'Collapse ppmatrix' })).toBeVisible();
  await actor.click(screen.getByRole('button', { name: 'Collapse all' }));
  reopened.unmount();

  renderApp('/inventory/map');
  expect(await screen.findByRole('button', { name: 'Expand ppmatrix' })).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Renamed cluster' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'progbox' })).not.toBeInTheDocument();
});
