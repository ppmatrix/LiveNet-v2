import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { emptyDiscoveryHistory, failure, json, mockHttp, page, resource, user } from '../test/http';
import type { Check } from '../api/monitoring';
import { renderApp } from '../test/renderApp';

const eceng = { ...resource, display_name: 'ecEng', resource_type: 'container' };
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
const completeMap = {
  resources: [pve01, cloudflare, pve, vm, eceng],
  edges: [{ host_id: pve01.id, guest_id: cloudflare.id }, { host_id: pve.id, guest_id: vm.id },
    { host_id: vm.id, guest_id: eceng.id }],
};

function setup({ canMonitor = true, readCheck = check, hostsError = false, overview = completeMap,
  failMetrics = false } = {}) {
  return mockHttp((url, options) => {
    expect(options.method ?? 'GET').toBe('GET');
    if (url.pathname.endsWith('/auth/me')) return json({ user: { ...user,
      roles: ['inventory_reader', ...(canMonitor ? ['monitoring_reader'] : [])] } });
    if (url.pathname.endsWith('/auth/csrf')) return json({ csrf_token: 'map-test-csrf' });
    if (url.pathname === inventory) return json(page([eceng]));
    if (url.pathname === '/api/v1/inventory/map') return hostsError
      ? failure(500, 'internal_error') : json(overview);
    if (url.pathname === inventory + '/' + cloudflare.id) return json(cloudflare);
    if (url.pathname === inventory + '/' + eceng.id) return json(eceng);
    if (url.pathname === inventory + '/' + host.id) return json(overview.resources.find(item => item.id === host.id) ?? vm);
    if (url.pathname === inventory + '/' + pve.id) return json(pve);
    if (url.pathname === inventory + '/' + cloudflare.id + '/proxmox') return json({ state: 'not_configured' });
    if (url.pathname === inventory + '/' + vm.id + '/proxmox') return json(failMetrics
      ? { state: 'unavailable' } : metrics);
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
  it('mostra o ecEng sem alojamento confirmado na vista focada', async () => {
    setup({ overview: { resources: [], edges: [] } });
    renderApp(focusedEceng);
    expect(await screen.findByText('Alojamento por confirmar')).toBeVisible();
    expect(await screen.findByText('TCP 192.0.2.1:443')).toBeVisible();
    expect(screen.getByText('Disponível')).toBeVisible();
    expect(screen.getByText('Atual')).toBeVisible();
    expect(document.querySelector('time')).toHaveAttribute('datetime', check.last_result?.completed_at);
  });

  it('expande por teclado sem selecionar e mantém a ficha acessível sem Monitoring', async () => {
    const http = setup({ canMonitor: false, overview: {
      resources: [host, eceng], edges: [{ host_id: host.id, guest_id: eceng.id }],
    } });
    renderApp(focusedEceng);
    const graph = await screen.findByRole('region', { name: 'Relações de alojamento' });
    const toggle = await within(graph).findByRole('button', { name: 'Recolher Alojador de teste' });
    const detail = screen.getByRole('region', { name: 'ecEng' });
    const keyboard = userEvent.setup();
    screen.getByRole('link', { name: 'Ver mapa completo' }).focus();
    await keyboard.tab();
    expect(toggle).toHaveFocus();
    await keyboard.keyboard(' ');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(within(graph).queryByRole('button', { name: /^ecEng/ })).not.toBeInTheDocument();
    expect(within(detail).getByRole('link', { name: 'Abrir ficha de ecEng' })).toBeVisible();
    await keyboard.keyboard('{Enter}');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    await keyboard.tab();
    const hostButton = within(graph).getByRole('button', { name: /^Alojador de teste/ });
    expect(hostButton).toHaveFocus();
    await keyboard.keyboard('{Enter}');
    expect(hostButton).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('heading', { name: 'Disponibilidade' })).not.toBeInTheDocument();
    await keyboard.click(screen.getByRole('link', { name: 'Abrir ficha de Alojador de teste' }));
    expect(await screen.findByRole('heading', { name: host.display_name, level: 1 })).toBeVisible();
    expect(http.mock.calls.some(([url]) => String(url).includes('/monitoring/'))).toBe(false);
  });

  it('mostra um resultado desatualizado sem o apresentar como disponibilidade atual', async () => {
    setup({ readCheck: { ...check, effective_state: 'stale', freshness: 'stale' } });
    renderApp(focusedEceng);
    expect((await screen.findAllByText('Desatualizado')).length).toBe(2);
    expect(document.querySelector('.inventory-map-status')).toHaveTextContent('Desatualizado');
    expect(screen.getByText('Estado confirmado')).toBeVisible();
  });

  it('mostra a ausência de resultados', async () => {
    setup({ readCheck: { ...check, freshness: 'never_observed', confirmed_state: 'unknown', effective_state: 'unknown',
      last_observation_at: null, last_result: null } });
    renderApp(focusedEceng);
    expect(await screen.findByText('Sem observação válida')).toBeVisible();
    expect(screen.getAllByText('Sem resultados')).toHaveLength(2);
    expect(document.querySelector('time')).toBeNull();
  });

  it('distingue uma falha da consulta da inexistência de relação', async () => {
    setup({ hostsError: true });
    renderApp(focusedEceng);
    expect(await screen.findByText('Não foi possível consultar o alojamento.')).toBeVisible();
    expect(screen.queryByText('Alojamento por confirmar')).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Abrir ficha de ecEng' })).toBeVisible();
  });

  it('apresenta uma visão geral vazia quando não há relações visíveis', async () => {
    setup({ overview: { resources: [], edges: [] } });
    renderApp('/inventory/map');
    expect(await screen.findByRole('heading', { name: 'Sem ramos de alojamento' })).toBeVisible();
  });

  it('abre os dois ramos pelo Inventário e permite regressar de um mapa focado', async () => {
    setup({ readCheck: { ...check, ipv4: '10.10.77.160' } });
    renderApp('/inventory');
    await userEvent.click(await screen.findByRole('link', { name: 'Mapa' }));
    await userEvent.click(await screen.findByRole('button', { name: /cloudflare/ }));
    expect(screen.getByRole('link', { name: 'Abrir ficha de cloudflare' }))
      .toHaveAttribute('href', '/inventory/' + cloudflare.id);
    expect(screen.getByRole('button', { name: /^pve01/ })).toBeVisible();
    await userEvent.click(screen.getByRole('button', { name: /^eceng-final/ }));
    expect(await screen.findByText('12,5 %')).toBeVisible();
    await userEvent.click(screen.getByRole('button', { name: 'Expandir eceng-final' }));
    await userEvent.click(screen.getByRole('button', { name: /^ecEng/ }));
    expect(await screen.findByText('TCP 10.10.77.160:443')).toBeVisible();
    expect(screen.getByRole('button', { name: /^pve02/ })).toBeVisible();
  });

  it('seleciona cloudflare por ligação direta e regressa ao mapa completo', async () => {
    setup();
    renderApp('/inventory/map?resource=' + cloudflare.id);
    await screen.findByRole('button', { name: 'Recolher pve01' });
    expect(screen.getByRole('button', { name: /^cloudflare/ })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('button', { name: /^eceng-final/ })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('link', { name: 'Ver mapa completo' }));
    expect(await screen.findByRole('button', { name: /^eceng-final/ })).toBeVisible();
    expect(screen.getByRole('button', { name: /cloudflare/ })).toBeVisible();
  });

  it('navega pela cadeia pve02 → eceng-final → ecEng e mostra as métricas da VM', async () => {
    setup({ readCheck: { ...check, ipv4: '10.10.77.160' } });
    renderApp(focusedEceng);
    const graph = await screen.findByRole('region', { name: 'Relações de alojamento' });
    await within(graph).findByRole('button', { name: 'Recolher pve02' });
    expect([...graph.querySelectorAll('button strong')].map(label => label.textContent))
      .toEqual(['pve02', 'eceng-final', 'ecEng']);
    expect(within(graph).getAllByText(/^Alojado/)).toHaveLength(2);
    expect(await screen.findByText('TCP 10.10.77.160:443')).toBeVisible();

    for (const [label, target] of [
      ['pve02', pve], ['eceng-final', vm], ['^ecEng', eceng],
    ] as const) {
      const currentGraph = await screen.findByRole('region', { name: 'Relações de alojamento' });
      await userEvent.click(await within(currentGraph).findByRole('button', { name: new RegExp('^' + label.replace(/^\^/, '')) }));
      const link = screen.getByRole('link', { name: 'Abrir ficha de ' + target.display_name });
      expect(link).toHaveAttribute('href', '/inventory/' + target.id);
      if (target === vm) expect(await screen.findByText('Em execução')).toBeVisible();
      await userEvent.click(link);
      expect(await screen.findByRole('heading', { name: target.display_name, level: 1 })).toBeVisible();
      if (target === vm) {
        expect(await screen.findByText('Em execução')).toBeVisible();
        expect(screen.getByText('12,5 %')).toBeVisible();
        expect(screen.getByText('1 GiB de 4 GiB')).toBeVisible();
        expect(document.querySelector('time')).toHaveAttribute('datetime', metrics.observed_at);
      }
      if (target !== eceng) {
        await userEvent.click(screen.getByRole('link', { name: /voltar ao inventário/i }));
        await userEvent.click(screen.getByRole('link', { name: 'Mapa' }));
        if (target === vm) await userEvent.click(await screen.findByRole('button', { name: 'Expandir eceng-final' }));
      }
    }
  });

  it('apresenta falha de recolha sem indicar VM desligada', async () => {
    setup({ failMetrics: true });
    renderApp('/inventory/' + vm.id);
    expect(await screen.findByText('Dados Proxmox indisponíveis.')).toBeVisible();
    expect(screen.queryByText('Desligada')).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: vm.display_name, level: 1 })).toBeVisible();
  });

});
