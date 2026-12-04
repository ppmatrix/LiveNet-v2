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
const duplicate = { ...resource, id: '00b10fb6-2dc3-49ab-a146-f125b47a2c6e',
  display_name: 'demo-vm', resource_type: 'virtual_machine' };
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
      return json({ resources: [cluster, network, host, vm, duplicate], edges: [
        { parent_id: network.id, child_id: cluster.id, relation_type: 'connected_to' },
        { parent_id: cluster.id, child_id: host.id, relation_type: 'member_of' },
        { parent_id: host.id, child_id: vm.id, relation_type: 'hosts' },
      ] });
    }
    if (url.pathname.endsWith('/' + resource.id + '/proxmox')) return json({ state: 'not_configured' });
    if (url.pathname.endsWith('/proxmox/candidates')) return json({ topology, visibility: { known_missing: 1, templates_excluded: 0 }, items: [
      { vmid: 109, kind: 'qemu', name: 'demo-vm', node: 'pve02' },
      { vmid: 500, kind: 'lxc', name: 'demo-ct', node: 'pve01' },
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
        { vmid: 109, kind: 'qemu', name: 'demo-vm', node: 'pve02',
          decision: { mode: 'associate', resource_id: resource.id } },
        { vmid: 500, kind: 'lxc', name: 'demo-ct', node: 'pve01', decision: { mode: 'create' } },
      ] });
      return json({ topology: { state: 'approved', resource_id: cluster.id }, items: [
        { vmid: 500, state: 'review', reason: 'hosting_conflict' },
        { vmid: 109, state: 'approved', resource_id: resource.id, node_resource_id: resource.id },
      ] });
    }
    return failure(404, 'not_found');
  });
}

describe('Importação Proxmox', () => {
  it('lista antes da aprovação, permite rever uma VM e um contentor e mostra conflitos', async () => {
    const http = setup(['inventory_editor']);
    renderApp('/inventory');
    await userEvent.click(await screen.findByRole('link', { name: 'Consultar Proxmox' }));
    expect(await screen.findByText('demo-ct')).toBeVisible();
    expect(http.mock.calls.some(([, options]) => options?.method === 'POST')).toBe(false);
    await userEvent.selectOptions(screen.getByLabelText('Tipo de convidado'), 'lxc');
    expect(screen.getByText(/^1 de 2 convidados/)).toBeVisible();
    expect(screen.queryByText('demo-vm')).not.toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText('Tipo de convidado'), 'all');
    expect(await screen.findByText('Várias fichas com o mesmo nome.')).toBeVisible();
    await userEvent.click(screen.getByRole('checkbox', { name: 'Selecionar CT 500' }));
    await userEvent.click(screen.getByRole('checkbox', { name: 'Selecionar VM 109' }));
    expect(screen.getByRole('button', { name: 'Aprovar topologia e entradas (2)' })).toBeDisabled();
    await userEvent.selectOptions(screen.getByLabelText('Ficha para VM 109'), resource.id);
    await userEvent.selectOptions(screen.getByLabelText('Ficha para CT 500'), 'create');
    await userEvent.selectOptions(await screen.findByLabelText('Ficha do cluster'), cluster.id);
    await userEvent.selectOptions(screen.getByLabelText('Ficha de pve02'), host.id);
    await userEvent.selectOptions(screen.getByLabelText('Rede do cluster'), network.id);
    await userEvent.click(screen.getByRole('button', { name: 'Aprovar topologia e entradas (2)' }));
    expect(await screen.findByRole('link', { name: 'Abrir ficha VM 109' }))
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
