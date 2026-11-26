import { act, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { emptyDiscoveryHistory, failure, json, mockHttp, resource, user } from '../test/http';
import type { Handler } from '../test/http';
import { renderApp } from '../test/renderApp';

const stamp = '2026-11-26T12:34:48Z';
const check = {
  id: 'check', resource_id: resource.id, resource_name: resource.display_name, identifier_id: 'identifier',
  namespace: 'lab', ipv4: '10.42.0.9', port: 443, check_type: 'tcp', interval_seconds: 60,
  timeout_ms: 3000, row_version: 1, revision: 1, enabled: true, authorized: true,
  effective_state: 'up', operational_condition: 'ready', confirmed_state: 'up', freshness: 'fresh',
  last_observation_at: stamp, last_result: { completed_at: stamp, duration_ms: 0, technical_code: 'connected' },
};
const paused = { ...check, id: 'disabled', port: 80, enabled: false, authorized: false, effective_state: 'disabled',
  operational_condition: 'disabled', last_result: null };
const data = {
  items: [check, paused], total: 2, page: 1, per_page: 20,
  summary: { total: 2, enabled: 1, disabled: 1, connected: 1, failed: 0, no_results: 1 },
  service: { state: 'leader_present', network_paused: false, observed_at: stamp },
  events: [
    { id: 'down', resource_id: resource.id, resource_name: resource.display_name, ipv4: check.ipv4, port: 443, occurred_at: stamp, after_state: 'down' },
    { id: 'up', resource_id: resource.id, resource_name: resource.display_name, ipv4: check.ipv4, port: 443, occurred_at: stamp, after_state: 'up' },
  ],
};

function http(overview: Handler) {
  return mockHttp((url, options) => {
    if (url.pathname.endsWith('/auth/me')) return json({ user: { ...user, roles: ['inventory_reader', 'monitoring_reader'] } });
    if (url.pathname.endsWith('/auth/csrf')) return json({ csrf_token: 'monitoring-csrf' });
    if (url.pathname.endsWith('/monitoring/overview')) return overview(url, options);
    if (url.pathname.endsWith('/monitoring/checks')) return json({ ...data, items: [check], total: 1 });
    if (url.pathname.endsWith('/identifiers')) return json({ items: [], total: 0, page: 1, per_page: 20, resource_row_version: 1 });
    if (url.pathname.endsWith('/history')) return emptyDiscoveryHistory(url);
    if (url.pathname.endsWith('/inventory/resources/' + resource.id)) return json(resource);
    throw new Error('Unexpected HTTP request: ' + url.pathname);
  });
}

function renderPage() {
  return renderApp('/monitoring');
}

afterEach(() => vi.useRealTimers());

describe('visão global de Monitoring', () => {
  it('mostra resumo, worker, autorização, histórico e ligação para Disponibilidade', async () => {
    http(() => json(data));
    renderPage();
    expect(await screen.findByText('Worker ativo · liderança detetada')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Monitorização' })).toHaveAttribute('href', '/monitoring');
    expect(document.querySelector('.workspace-name')).toHaveTextContent('Monitorização');
    expect(screen.getByText('Total de checks').nextElementSibling).toHaveTextContent('2');
    const table = within(screen.getByRole('table', { name: 'Checks configurados' }));
    expect(table.getByRole('cell', { name: 'Habilitado' })).toBeInTheDocument();
    expect(table.getByRole('cell', { name: 'Autorizado' })).toBeInTheDocument();
    expect(table.getByRole('cell', { name: 'Não autorizado' })).toBeInTheDocument();
    expect(table.getByRole('cell', { name: '0 ms' })).toBeInTheDocument();
    const events = within(screen.getByRole('region', { name: 'Eventos recentes' }));
    expect(events.getByText('Indisponibilidade')).toBeInTheDocument();
    expect(events.getByText('Recuperação')).toBeInTheDocument();
    const link = within(table.getByRole('row', { name: /10\.42\.0\.9:443/ })).getByRole('link', { name: resource.display_name });
    expect(link).toHaveAttribute('href', '/inventory/' + resource.id + '#disponibilidade');
    await userEvent.click(link);
    expect(await screen.findByRole('region', { name: 'Disponibilidade' })).toHaveAttribute('id', 'disponibilidade');
  });

  it('apresenta erro, permite atualizar e mostra estados vazios', async () => {
    let reads = 0;
    http(() => ++reads === 1 ? failure(503, 'monitoring_unavailable') :
      json({ ...data, items: [], total: 0, events: [], summary: Object.fromEntries(Object.keys(data.summary).map(key => [key, 0])) }));
    renderPage();
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Atualizar' }));
    expect(await screen.findByText('Sem checks configurados')).toBeInTheDocument();
    expect(screen.getByText('Sem eventos de indisponibilidade ou recuperação.')).toBeInTheDocument();
  });

  it('explica quando um check habilitado não está autorizado a executar', async () => {
    http(() => json({ ...data, items: [{ ...check, authorized: false }] }));
    renderPage();
    expect(await screen.findByText('Não executável · destino não autorizado')).toBeInTheDocument();
    expect(screen.getByRole('cell', { name: 'Habilitado' })).toBeInTheDocument();
  });

  it('atualiza periodicamente só por GET e termina a consulta ao sair', async () => {
    vi.useFakeTimers();
    let reads = 0;
    http((_url, options) => {
      expect(options.method ?? 'GET').toBe('GET');
      return json(++reads === 1 ? data : {
        ...data, service: { ...data.service, state: 'inactive' },
        items: [{ ...check, authorized: null, effective_state: 'blocked' }, paused],
      });
    });
    const view = renderPage();
    const tick = async (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
    await tick(0);
    expect(screen.getByText('Worker ativo · liderança detetada')).toBeInTheDocument();
    expect(reads).toBe(1);
    await tick(15_000);
    expect(screen.getByText('Worker parado · sem liderança')).toBeInTheDocument();
    expect(screen.getByText('Não executável · worker parado')).toBeInTheDocument();
    expect(screen.getByText('Por confirmar')).toBeInTheDocument();
    expect(reads).toBe(2);
    view.unmount();
    await tick(15_000);
    expect(reads).toBe(2);
  });
});
