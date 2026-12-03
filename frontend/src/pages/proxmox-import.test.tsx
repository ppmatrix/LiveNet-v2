import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { mockHttp, json, failure, user, resource, page } from '../test/http';
import { renderApp } from '../test/renderApp';

const cluster = { ...resource, id: '9e31303b-bc64-4d0c-91b5-ade85d11abd7',
  display_name: 'Proxmox', resource_type: 'cluster' };
const network = { ...resource, id: '2744db23-e39b-4608-bf1a-0e13f8a48cc8',
  display_name: 'ppmatrix', resource_type: 'network' };
const host = { ...resource, id: '272b1a76-a172-4314-a4fe-eef7b706bff3',
  display_name: 'pve02', resource_type: 'physical_host' };
const topology = { cluster_id: 'test-cluster', nodes: ['pve01', 'pve02'] };

function setup(roles: string[], conflict = false) {
  return mockHttp((url, options) => {
    if (url.pathname.endsWith('/auth/me')) return json({ user: { ...user, roles } });
    if (url.pathname.endsWith('/auth/csrf')) return json({ csrf_token: 'csrf-fixture' });
    if (url.pathname.endsWith('/inventory/resources')) return json(page());
    if (url.pathname.endsWith('/inventory/resources/' + resource.id)) return json({
      ...resource, display_name: 'demo-vm', resource_type: 'virtual_machine',
    });
    if (url.pathname.endsWith('/inventory/map')) {
      const vm = { ...resource, display_name: 'demo-vm', resource_type: 'virtual_machine' };
      return json({ resources: [cluster, network, host, vm], edges: [
        { parent_id: network.id, child_id: cluster.id, relation_type: 'connected_to' },
        { parent_id: cluster.id, child_id: host.id, relation_type: 'member_of' },
        { parent_id: host.id, child_id: vm.id, relation_type: 'hosts' },
      ] });
    }
    if (url.pathname.endsWith('/' + resource.id + '/proxmox')) return json({ state: 'not_configured' });
    if (url.pathname.endsWith('/proxmox/candidates')) return json({ topology, items: [
      { vmid: 108, name: 'eceng-final', node: 'pve02' },
      { vmid: 109, name: 'demo-vm', node: 'pve02' },
    ] });
    if (url.pathname.endsWith('/proxmox/approvals')) {
      expect(options.headers).toMatchObject({ 'X-CSRF-Token': 'csrf-fixture' });
      if (conflict) return json({ items: [], topology: {
        state: 'review', reason: 'member_of_conflict', subject: 'pve02', expected: 'Proxmox',
        current_source: 'pve02', current_target: 'Outro cluster',
      } });
      expect(JSON.parse(String(options.body))).toEqual({
        topology: { ...topology, cluster_resource_id: cluster.id, node_resource_ids: { pve02: host.id },
          network_resource_id: network.id }, items: [
        { vmid: 108, name: 'eceng-final', node: 'pve02' },
        { vmid: 109, name: 'demo-vm', node: 'pve02' },
      ] });
      return json({ topology: { state: 'approved', resource_id: cluster.id }, items: [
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
    await userEvent.selectOptions(await screen.findByLabelText('Ficha do cluster'), cluster.id);
    await userEvent.selectOptions(screen.getByLabelText('Ficha de pve02'), host.id);
    await userEvent.selectOptions(screen.getByLabelText('Rede do cluster'), network.id);
    await userEvent.click(screen.getByRole('button', { name: 'Aprovar topologia e VMs (2)' }));
    expect(await screen.findByRole('link', { name: 'Abrir ficha da VM 109' }))
      .toHaveAttribute('href', '/inventory/' + resource.id);
    expect(screen.getByText(/relação de alojamento incompatível/)).toBeVisible();
    await userEvent.click(screen.getByRole('link', { name: 'Ver no Mapa' }));
    expect(await screen.findByRole('button', { name: /^pve02/ })).toBeVisible();
    expect(screen.getByRole('button', { name: /demo-vm/ })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText(/^Alojado/)).toBeVisible();
  });

  it('mostra a pertença divergente na revisão', async () => {
    setup(['inventory_editor'], true);
    renderApp('/inventory/proxmox');
    await screen.findByLabelText('Ficha do cluster');
    await userEvent.click(screen.getByRole('button', { name: 'Aprovar topologia' }));
    expect(await screen.findByText(/pve02 → Outro cluster/)).toBeVisible();
  });

  it('uma conta de leitura consulta candidatos sem poder aprovar', async () => {
    setup(['inventory_reader']);
    renderApp('/inventory/proxmox');
    expect(await screen.findByText('demo-vm')).toBeVisible();
    expect(screen.queryByRole('button', { name: /Aprovar/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  });
});
