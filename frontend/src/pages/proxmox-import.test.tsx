import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { mockHttp, json, failure, user, resource, page } from '../test/http';
import { renderApp } from '../test/renderApp';

function setup(roles: string[]) {
  return mockHttp((url, options) => {
    if (url.pathname.endsWith('/auth/me')) return json({ user: { ...user, roles } });
    if (url.pathname.endsWith('/auth/csrf')) return json({ csrf_token: 'csrf-fixture' });
    if (url.pathname.endsWith('/inventory/resources')) return json(page());
    if (url.pathname.endsWith('/inventory/resources/' + resource.id)) return json({
      ...resource, display_name: 'demo-vm', resource_type: 'virtual_machine',
    });
    if (url.pathname.endsWith('/inventory/map')) {
      const vm = { ...resource, display_name: 'demo-vm', resource_type: 'virtual_machine' };
      const host = { ...resource, id: '272b1a76-a172-4314-a4fe-eef7b706bff3',
        display_name: 'pve02', resource_type: 'physical_host' };
      return json({ resources: [host, vm], edges: [{ parent_id: host.id, child_id: vm.id, relation_type: 'hosts' as const }] });
    }
    if (url.pathname.endsWith('/' + resource.id + '/proxmox')) return json({ state: 'not_configured' });
    if (url.pathname.endsWith('/proxmox/candidates')) return json({ items: [
      { vmid: 108, name: 'eceng-final', node: 'pve02' },
      { vmid: 109, name: 'demo-vm', node: 'pve02' },
    ] });
    if (url.pathname.endsWith('/proxmox/approvals')) {
      expect(options.headers).toMatchObject({ 'X-CSRF-Token': 'csrf-fixture' });
      expect(JSON.parse(String(options.body))).toEqual({ items: [
        { vmid: 108, name: 'eceng-final', node: 'pve02' },
        { vmid: 109, name: 'demo-vm', node: 'pve02' },
      ] });
      return json({ items: [
        { vmid: 108, state: 'review', reason: 'hosting_conflict' },
        { vmid: 109, state: 'approved', resource_id: resource.id, node_resource_id: resource.id },
      ] });
    }
    return failure(404, 'not_found');
  });
}

describe('Importação Proxmox', () => {
  it('lista antes da aprovação, permite selecionar duas VMs e mostra conflitos', async () => {
    const http = setup(['inventory_editor']);
    renderApp('/inventory');
    await userEvent.click(await screen.findByRole('link', { name: 'Consultar Proxmox' }));
    expect(await screen.findByText('eceng-final')).toBeVisible();
    expect(http.mock.calls.some(([, options]) => options?.method === 'POST')).toBe(false);
    await userEvent.click(screen.getByRole('checkbox', { name: 'Selecionar VM 108' }));
    await userEvent.click(screen.getByRole('checkbox', { name: 'Selecionar VM 109' }));
    await userEvent.click(screen.getByRole('button', { name: 'Aprovar selecionadas (2)' }));
    expect(await screen.findByRole('link', { name: 'Abrir ficha da VM 109' }))
      .toHaveAttribute('href', '/inventory/' + resource.id);
    expect(screen.getByText(/relação de alojamento incompatível/)).toBeVisible();
    await userEvent.click(screen.getByRole('link', { name: 'Ver no Mapa' }));
    expect(await screen.findByRole('button', { name: /^pve02/ })).toBeVisible();
    expect(screen.getByRole('button', { name: /demo-vm/ })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText(/^Alojado/)).toBeVisible();
  });

  it('uma conta de leitura consulta candidatos sem poder aprovar', async () => {
    setup(['inventory_reader']);
    renderApp('/inventory/proxmox');
    expect(await screen.findByText('demo-vm')).toBeVisible();
    expect(screen.queryByRole('button', { name: /Aprovar/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  });
});
