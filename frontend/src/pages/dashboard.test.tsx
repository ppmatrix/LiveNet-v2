import { fireEvent, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { InventoryMapData, MapResource } from '../api/inventory';
import { json, mockHttp, user } from '../test/http';
import { renderApp } from '../test/renderApp';

function card(id: string, display_name: string, resource_type = 'service', link: string | null = 'https://app.lab'): MapResource {
  return { id, display_name, resource_type, link, manual_power: null, has_image: false };
}

const tccc = { ...card('tccc', 'TensorCore Control Center'), has_image: true };
const cbs = card('cbs', 'CBS');
const faceid = card('faceid', 'FaceID', 'container');
const tensor = card('tensor', 'TensorCore', 'physical_host');
const network = card('network', 'ppmatrix', 'network');

function setup(data: () => InventoryMapData, account = () => ({ ...user, roles: ['inventory_reader', 'monitoring_reader'] })) {
  return mockHttp(url => {
    if (url.pathname.endsWith('/auth/me')) return json({ user: account() });
    if (url.pathname.endsWith('/auth/csrf')) return json({ csrf_token: 'dashboard-test' });
    if (url.pathname.endsWith('/inventory/map')) return json(data());
    if (url.pathname.endsWith('/monitoring/resource-availability')) return json({ items: [
      { resource_id: tccc.id, state: 'up' }, { resource_id: faceid.id, state: 'unknown' },
    ] });
    throw new Error('Unexpected request: ' + url.pathname);
  });
}

function apps() {
  return within(screen.getByRole('list', { name: 'Apps' }));
}

function names() {
  return apps().getAllByRole('heading', { level: 2 }).map(heading => heading.textContent);
}

describe('Dashboard', () => {
  it('lança apenas apps com HTTP(S) e apresenta os dados visíveis do Mapa', async () => {
    setup(() => ({
      resources: [tccc, faceid, tensor, network, card('missing', 'Missing URL', 'service', null),
        card('invalid', 'Invalid URL', 'service', 'javascript:alert(1)')],
      edges: [
        { parent_id: tensor.id, child_id: tccc.id, relation_type: 'hosts' },
        { parent_id: network.id, child_id: tccc.id, relation_type: 'connected_to' },
        { parent_id: network.id, child_id: faceid.id, relation_type: 'connected_to' },
      ],
    }));
    renderApp('/dashboard');
    const launch = await screen.findByRole('link', { name: 'TensorCore Control Center (opens in a new tab)' });
    expect(names()).toEqual(['TensorCore Control Center', 'FaceID']);
    expect(launch).toHaveAttribute('href', tccc.link);
    expect(launch).toHaveAttribute('target', '_blank');
    expect(launch).toHaveAttribute('rel', 'noopener noreferrer');
    expect(new URL(launch.querySelector('img')!.src).pathname).toBe('/api/v1/inventory/resources/tccc/image');
    expect(await within(launch).findByText('Available')).toBeVisible();
    expect(launch).toHaveAccessibleDescription(/Hosted · TensorCore.*Service.*Available/);
    const container = apps().getByRole('link', { name: /^FaceID/ });
    expect(container).toHaveAccessibleDescription(/Connected to network · ppmatrix.*Container.*Unconfirmed/);
  });

  it('reordena por arrasto ou teclado, descarta Cancel e reconcilia a ordem guardada por utilizador', async () => {
    let resources = [tccc, cbs, faceid];
    let account = user;
    setup(() => ({ resources, edges: [] }), () => account);
    const actor = userEvent.setup();
    const first = renderApp('/dashboard');
    await screen.findByRole('heading', { name: 'FaceID' });
    await actor.click(screen.getByRole('button', { name: 'Edit layout' }));
    expect(apps().queryAllByRole('link')).toHaveLength(0);
    const dataTransfer = { setData: vi.fn() };
    fireEvent.dragStart(apps().getByRole('heading', { name: 'FaceID' }).closest('li')!, { dataTransfer });
    fireEvent.dragOver(apps().getByRole('heading', { name: 'TensorCore Control Center' }).closest('li')!, { dataTransfer });
    fireEvent.drop(apps().getByRole('heading', { name: 'TensorCore Control Center' }).closest('li')!, { dataTransfer });
    expect(names()).toEqual(['FaceID', 'TensorCore Control Center', 'CBS']);
    await actor.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(names()).toEqual(['TensorCore Control Center', 'CBS', 'FaceID']);

    await actor.click(screen.getByRole('button', { name: 'Edit layout' }));
    screen.getByRole('button', { name: 'Move CBS earlier' }).focus();
    await actor.keyboard('{Enter}');
    await actor.click(screen.getByRole('button', { name: 'Save' }));
    expect(names()).toEqual(['CBS', 'TensorCore Control Center', 'FaceID']);
    first.unmount();

    resources = [tccc, { ...faceid, link: null }, cbs, card('eceng', 'ecEng')];
    const second = renderApp('/dashboard');
    await screen.findByRole('heading', { name: 'ecEng' });
    expect(names()).toEqual(['CBS', 'TensorCore Control Center', 'ecEng']);
    second.unmount();

    account = { ...user, id: '84e22cbb-2efc-452a-8d81-145daf857511' };
    renderApp('/dashboard');
    await screen.findByRole('heading', { name: 'ecEng' });
    expect(names()).toEqual(['TensorCore Control Center', 'CBS', 'ecEng']);
  });

  it('não consulta o Mapa sem uma permissão de leitura do Inventário', async () => {
    const fetch = setup(() => ({ resources: [tccc], edges: [] }), () => ({ ...user, roles: ['monitoring_reader'] }));
    renderApp('/dashboard');
    expect(await screen.findByRole('alert')).toHaveTextContent('You do not have permission to view Inventory.');
    expect(fetch.mock.calls.map(([url]) => new URL(String(url)).pathname)).not.toContain('/api/v1/inventory/map');
  });
});
