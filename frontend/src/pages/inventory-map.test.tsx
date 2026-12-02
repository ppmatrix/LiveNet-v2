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
const inventory = '/api/v1/inventory/resources';

function setup({ hosts = [host], canMonitor = true, readCheck = check, hostsError = false, duplicates = false } = {}) {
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
    if (url.pathname === inventory + '/' + host.id) return json(host);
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
});
