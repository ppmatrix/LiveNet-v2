import { act, fireEvent, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { emptyDiscoveryHistory, failure, json, mockHttp, resource, user } from '../test/http';
import type { Handler } from '../test/http';
import { renderApp } from '../test/renderApp';

const stamp = '2026-11-26T12:34:48Z';
const endpoint = { resource_id: resource.id, resource_name: resource.display_name, ipv4: '10.42.0.9', port: 443 };
const data = {
  page: 1, per_page: 20, total: 2,
  service: { state: 'leader_present', network_paused: false, observed_at: stamp },
  resources: [{ id: resource.id, display_name: resource.display_name }],
  problems: [
    { ...endpoint, check_id: 'down', kind: 'outage', last_observation_at: stamp },
    { ...endpoint, port: 22, check_id: 'old', kind: 'stale', last_observation_at: stamp },
    { ...endpoint, port: 80, check_id: 'new', kind: 'no_results', last_observation_at: null },
  ],
  events: [
    { ...endpoint, id: 'recovery', occurred_at: stamp, after_state: 'up' },
    { ...endpoint, id: 'outage', occurred_at: '2026-11-26T00:15:26Z', after_state: 'down' },
  ],
};

function http(alerts: Handler) {
  return mockHttp((url, options) => {
    if (url.pathname.endsWith('/auth/me')) return json({ user: { ...user, roles: ['inventory_reader', 'monitoring_reader'] } });
    if (url.pathname.endsWith('/auth/csrf')) return json({ csrf_token: 'alerts-csrf' });
    if (url.pathname.endsWith('/monitoring/alerts')) return alerts(url, options);
    if (url.pathname.endsWith('/monitoring/checks')) return json({ items: [], total: 0, page: 1, per_page: 20 });
    if (url.pathname.endsWith('/identifiers')) return json({ items: [], total: 0, page: 1, per_page: 20, resource_row_version: 1 });
    if (url.pathname.endsWith('/history')) return emptyDiscoveryHistory(url);
    if (url.pathname.endsWith('/inventory/resources/' + resource.id)) return json(resource);
    throw new Error('Unexpected HTTP request: ' + url.pathname);
  });
}

afterEach(() => vi.useRealTimers());

describe('Alertas e Eventos', () => {
  it('separa indisponibilidade de falta de dados e liga ao recurso', async () => {
    http(() => json(data));
    renderApp('/alerts');
    expect(await screen.findByRole('link', { name: 'Alerts and Events' })).toHaveAttribute('href', '/alerts');
    expect(await screen.findByText('1 unavailable · 2 without a recent, valid observation')).toBeInTheDocument();
    const problems = within(screen.getByRole('table', { name: 'Current issues' }));
    expect(problems.getByText('Unavailable', { selector: 'span' })).toBeInTheDocument();
    expect(problems.getByText('No recent observation')).toBeInTheDocument();
    expect(problems.getByText('No results yet')).toBeInTheDocument();
    const history = within(screen.getByRole('table', { name: 'Event history' }));
    expect(history.getAllByRole('row').slice(1).map(row => within(row).getAllByRole('cell')[1]?.textContent))
      .toEqual(['Recovery', 'Outage']);
    const link = within(history.getByRole('row', { name: /Recovery/ })).getByRole('link', { name: resource.display_name });
    expect(link).toHaveAttribute('href', '/inventory/' + resource.id + '#disponibilidade');
    await userEvent.click(link);
    expect(await screen.findByRole('region', { name: 'Availability' })).toHaveAttribute('id', 'disponibilidade');
  });

  it('aplica filtros de recurso, tipo e período com o último dia incluído', async () => {
    const requests: URLSearchParams[] = [];
    http(url => {
      requests.push(url.searchParams);
      return json(url.searchParams.has('kind') ? { ...data, events:[], total:0 } : data);
    });
    renderApp('/alerts');
    await screen.findByRole('option', { name: resource.display_name });
    await userEvent.selectOptions(screen.getByLabelText('Resource'), resource.id);
    await userEvent.selectOptions(screen.getByLabelText('Event type'), 'recovery');
    fireEvent.change(screen.getByLabelText('From (UTC)'), { target: { value: '2026-11-25' } });
    fireEvent.change(screen.getByLabelText('To (UTC)'), { target: { value: '2026-11-26' } });
    await userEvent.click(screen.getByRole('button', { name: 'Apply filters' }));
    expect(await screen.findByText('No events match these filters.')).toBeInTheDocument();
    expect(Object.fromEntries(requests.at(-1) ?? [])).toEqual({
      page:'1', per_page:'20', resource_id:resource.id, kind:'recovery',
      from:'2026-11-25T00:00:00Z', to:'2026-11-27T00:00:00.000Z',
    });
  });

  it('atualiza por GET, mostra worker parado e recupera de falha de comunicação', async () => {
    vi.useFakeTimers();
    let reads = 0;
    http((_url, options) => {
      expect(options.method ?? 'GET').toBe('GET');
      reads++;
      if (reads === 2) return failure(503, 'monitoring_unavailable');
      return json(reads === 1 ? data : { ...data, problems:[], events:[], total:0,
        service:{...data.service, state:'inactive'} });
    });
    const view = renderApp('/alerts');
    const tick = async (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
    await tick(0);
    expect(reads).toBe(1);
    await tick(15_000);
    expect(screen.getByRole('alert')).toBeInTheDocument();
    await tick(15_000);
    expect(screen.getByText('Worker stopped.')).toBeInTheDocument();
    expect(screen.getByText('No issues recorded for the selected resources.')).toBeInTheDocument();
    expect(reads).toBe(3);
    view.unmount();
    await tick(15_000);
    expect(reads).toBe(3);
  });
});
