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

function setup({ hosts = [host], canMonitor = true, readCheck = check, hostsError = false, duplicates = false, parents = [] as typeof resource[], failMetrics = false } = {}) {
  return mockHttp((url, options) => {
    expect(options.method ?? 'GET').toBe('GET');
    if (url.pathname.endsWith('/auth/me')) return json({ user: { ...user,
      roles: ['inventory_reader', ...(canMonitor ? ['monitoring_reader'] : [])] } });
    if (url.pathname.endsWith('/auth/csrf')) return json({ csrf_token: 'map-test-csrf' });
    if (url.pathname === inventory) {
      if (url.searchParams.has('name')) expect(url.searchParams.get('name')).toBe('ecEng');
      return json(page(duplicates ? [eceng, { ...host, display_name: 'ecEng' }] : [eceng]));
    }
    if (url.pathname === inventory + '/' + eceng.id + '/hosts') return hostsError
      ? failure(500, 'internal_error') : json({ items: hosts });
    if (url.pathname === inventory + '/' + eceng.id) return json(eceng);
    if (url.pathname === inventory + '/' + host.id + '/hosts') return json({ items: parents });
    if (url.pathname === inventory + '/' + host.id) return json(hosts[0]);
    if (url.pathname === inventory + '/' + pve.id) return json(pve);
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
  it('abre pelo Inventário e mostra o ecEng sem alojamento confirmado', async () => {
    setup({ hosts: [] });
    renderApp('/inventory');
    await userEvent.click(await screen.findByRole('link', { name: 'Mapa' }));
    expect(await screen.findByText('Alojamento por confirmar')).toBeVisible();
    expect(await screen.findByText('TCP 192.0.2.1:443')).toBeVisible();
    expect(screen.getByText('Disponível')).toBeVisible();
    expect(screen.getByText('Atual')).toBeVisible();
    expect(document.querySelector('time')).toHaveAttribute('datetime', check.last_result?.completed_at);
  });

  it('seleciona com teclado, abre ambas as fichas e omite Monitoring sem a role', async () => {
    const http = setup({ canMonitor: false });
    renderApp('/inventory/map');
    const graph = await screen.findByRole('region', { name: 'Relações de alojamento' });
    expect(await within(graph).findByText('Aloja')).toBeVisible();
    const hostButton = within(graph).getByRole('button', { name: /Alojador de teste/ });
    const ecengButton = within(graph).getByRole('button', { name: /ecEng/ });
    const keyboard = userEvent.setup();
    screen.getByRole('link', { name: /voltar ao inventário/i }).focus();
    await keyboard.tab();
    expect(hostButton).toHaveFocus();
    await keyboard.keyboard('{Enter}');
    expect(hostButton).toHaveAttribute('aria-pressed', 'true');
    await keyboard.tab();
    expect(ecengButton).toHaveFocus();
    await keyboard.tab();
    expect(screen.getByRole('link', { name: 'Abrir ficha de Alojador de teste' })).toHaveFocus();
    expect(screen.queryByRole('heading', { name: 'Disponibilidade' })).not.toBeInTheDocument();
    await keyboard.keyboard('{Enter}');
    expect(await screen.findByRole('heading', { name: host.display_name, level: 1 })).toBeVisible();
    await keyboard.click(screen.getByRole('link', { name: /voltar ao inventário/i }));
    await keyboard.click(screen.getByRole('link', { name: 'Mapa' }));
    await keyboard.click(await screen.findByRole('link', { name: 'Abrir ficha de ecEng' }));
    expect(await screen.findByRole('heading', { name: 'ecEng', level: 1 })).toBeVisible();
    expect(http.mock.calls.some(([url]) => String(url).includes('/monitoring/'))).toBe(false);
  });

  it('mostra um resultado desatualizado sem o apresentar como disponibilidade atual', async () => {
    setup({ readCheck: { ...check, effective_state: 'stale', freshness: 'stale' } });
    renderApp('/inventory/map');
    expect((await screen.findAllByText('Desatualizado')).length).toBe(2);
    expect(document.querySelector('.inventory-map-status')).toHaveTextContent('Desatualizado');
    expect(screen.getByText('Estado confirmado')).toBeVisible();
  });

  it('mostra a ausência de resultados', async () => {
    setup({ readCheck: { ...check, freshness: 'never_observed', confirmed_state: 'unknown', effective_state: 'unknown',
      last_observation_at: null, last_result: null } });
    renderApp('/inventory/map');
    expect(await screen.findByText('Sem observação válida')).toBeVisible();
    expect(screen.getAllByText('Sem resultados')).toHaveLength(2);
    expect(document.querySelector('time')).toBeNull();
  });

  it('distingue uma falha da consulta da inexistência de relação', async () => {
    setup({ hostsError: true });
    renderApp('/inventory/map');
    expect(await screen.findByText('Não foi possível consultar o alojamento.')).toBeVisible();
    expect(screen.queryByText('Alojamento por confirmar')).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Abrir ficha de ecEng' })).toBeVisible();
  });

  it('recusa escolher um ecEng quando há mais de uma correspondência', async () => {
    const http = setup({ duplicates: true });
    renderApp('/inventory/map');
    expect(await screen.findByText('Identificação do ecEng por confirmar')).toBeVisible();
    expect(http.mock.calls.some(([url]) => String(url).endsWith('/hosts'))).toBe(false);
  });

  it('navega pela cadeia pve02 → eceng-final → ecEng e mostra as métricas da VM', async () => {
    setup({ hosts: [vm], parents: [pve], readCheck: { ...check, ipv4: '10.10.77.160' } });
    renderApp('/inventory/map');
    const graph = await screen.findByRole('region', { name: 'Relações de alojamento' });
    await within(graph).findByRole('button', { name: /pve02/ });
    expect(within(graph).getAllByRole('button').map(button => button.querySelector('strong')?.textContent))
      .toEqual(['pve02', 'eceng-final', 'ecEng']);
    expect(within(graph).getAllByText('Aloja')).toHaveLength(2);
    expect(await screen.findByText('TCP 10.10.77.160:443')).toBeVisible();

    for (const [label, target] of [
      ['pve02', pve], ['eceng-final', vm], ['^ecEng', eceng],
    ] as const) {
      const currentGraph = await screen.findByRole('region', { name: 'Relações de alojamento' });
      await userEvent.click(await within(currentGraph).findByRole('button', { name: new RegExp(label) }));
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
      }
    }
  });

  it('apresenta falha de recolha sem indicar VM desligada', async () => {
    setup({ hosts: [vm], parents: [pve], failMetrics: true });
    renderApp('/inventory/' + vm.id);
    expect(await screen.findByText('Dados Proxmox indisponíveis.')).toBeVisible();
    expect(screen.queryByText('Desligada')).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: vm.display_name, level: 1 })).toBeVisible();
  });

});
