import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { emptyDiscoveryHistory, failure, json, mockHttp, page, resource, user } from '../test/http';
import type { Handler } from '../test/http';
import { renderApp } from '../test/renderApp';

function inventoryHttp(handler: Handler, identity = user) {
  return mockHttp((url, options) => {
    if (url.pathname.endsWith('/auth/me')) return json({ user: identity });
    if (url.pathname.endsWith('/auth/csrf')) return json({ csrf_token: 'test-session-csrf' });
    if(url.pathname.includes('/discovery/resources/')&&url.pathname.endsWith('/history'))return emptyDiscoveryHistory(url);
    return handler(url, options);
  });
}

describe('inventário e detalhe', () => {
  it.each([['service', 'TensorCore Control Center'], ['container', 'FaceID']] as const)(
    'permite escolher, mudar e remover o alojamento de %s', async (kind, name) => {
      const browser = userEvent.setup();
      const application = { ...resource, display_name: name, resource_type: kind };
      const tensor = { ...resource, id: 'tensor', display_name: 'TensorCore', resource_type: 'physical_host' };
      const vm = { ...resource, id: 'vm', display_name: 'VM DEV', resource_type: 'virtual_machine' };
      const path = '/api/v1/inventory/resources/' + application.id;
      let current: typeof resource | undefined;
      let version = application.row_version;
      let next: string | null = tensor.id;
      inventoryHttp((url, options) => {
        if (url.pathname === path + '/hosting') return json({ current: current ? [current] : [], options: [tensor, vm], editable: true });
        if (url.pathname === path + '/hosts') return json({ items: current ? [current] : [] });
        if (url.pathname === path + '/networks') return json({ items: [] });
        if (url.pathname === path + '/identifiers') return json({ ...page([]), resource_row_version: version });
        if (url.pathname === path) {
          if (options.method === 'PATCH') {
            expect(JSON.parse(String(options.body))).toMatchObject({ hosted_on: next, row_version: version });
            current = [tensor, vm].find(host => host.id === next);
            version += 1;
          }
          return json({ ...application, row_version: version });
        }
        return failure(404, 'not_found');
      }, { ...user, roles: ['inventory_reader', 'inventory_editor'] });
      renderApp('/inventory/' + application.id + '/edit');
      for (const [before, after] of [['', tensor.id], [tensor.id, vm.id], [vm.id, null]] as const) {
        next = after;
        const field = await screen.findByLabelText('Hosted on');
        expect(field).toHaveValue(before);
        await browser.selectOptions(field, after ?? '');
        await browser.click(screen.getByRole('button', { name: 'Save resource' }));
        await screen.findByRole('heading', { name: application.display_name });
        if (after) {
          await screen.findByRole('link', { name: after === tensor.id ? tensor.display_name : vm.display_name });
          await browser.click(screen.getByRole('link', { name: 'Edit' }));
        } else {
          expect(await screen.findByText('No visible host.')).toBeVisible();
        }
      }
    });

  it('mostra os campos reais e navega da lista para o detalhe', async () => {
    mockHttp();
    renderApp();
    const link = await screen.findByRole('link', { name: /Router do laboratório/ });
    expect(screen.getByRole('columnheader', { name: 'Administrative status' })).toBeInTheDocument();
    expect(screen.getByText(resource.id)).toBeInTheDocument();
    expect(screen.getByRole('cell', { name: 'Active' })).toBeInTheDocument();
    await userEvent.click(link);
    await screen.findByRole('heading', { name: resource.display_name });
    expect(screen.getByText(resource.description!)).toBeInTheDocument();
    expect(screen.getByText('No additional attributes.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '← Back to Inventory' })).toHaveAttribute('href', '/inventory');
  });

  it('pagina com page/per_page e respeita a página devolvida', async () => {
    const fetchMock = inventoryHttp(url => json(page([resource], {
      total: 51, page: Number(url.searchParams.get('page')), per_page: 50,
    })));
    renderApp();
    await screen.findByRole('link', { name: /Router do laboratório/ });
    expect(screen.getByRole('button', { name: 'Previous' })).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: 'Next' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled());
    expect(screen.getByRole('button', { name: 'Previous' })).toBeEnabled();
    const last = fetchMock.mock.calls.at(-1)!;
    expect(new URL(String(last[0])).searchParams.get('page')).toBe('2');
    expect(new URL(String(last[0])).searchParams.get('per_page')).toBe('50');
  });

  it('envia apenas os filtros aprovados e reinicia a página ao filtrar', async () => {
    const fetchMock = inventoryHttp(url => json(page([resource], {
      page: Number(url.searchParams.get('page')), total: 101,
    })));
    renderApp('/inventory?page=2&per_page=50');
    await screen.findByRole('link', { name: /Router do laboratório/ });
    await userEvent.selectOptions(screen.getByLabelText('Resource type'), 'network_device');
    await waitFor(() => expect(new URL(String(fetchMock.mock.calls.at(-1)![0])).searchParams.get('resource_type')).toBe('network_device'));
    await userEvent.selectOptions(screen.getByLabelText('Administrative status'), 'maintenance');
    await waitFor(() => expect(new URL(String(fetchMock.mock.calls.at(-1)![0])).searchParams.get('administrative_state')).toBe('maintenance'));
    const params = new URL(String(fetchMock.mock.calls.at(-1)![0])).searchParams;
    expect(params.get('page')).toBe('1');
    expect([...params.keys()].sort()).toEqual(['administrative_state', 'page', 'per_page', 'resource_type']);
    expect(screen.queryByRole('searchbox')).not.toBeInTheDocument();
  });

  it('permite escolher dimensão de página até 100', async () => {
    const fetchMock = inventoryHttp(url => json(page([], { per_page: Number(url.searchParams.get('per_page')) })));
    renderApp();
    await screen.findByRole('heading', { name: 'No resources found' });
    await userEvent.selectOptions(screen.getByLabelText('Per page'), '100');
    await waitFor(() => expect(new URL(String(fetchMock.mock.calls.at(-1)![0])).searchParams.get('per_page')).toBe('100'));
  });

  it('mostra lista vazia sem inventar recursos', async () => {
    inventoryHttp(() => json(page([])));
    renderApp();
    await screen.findByRole('heading', { name: 'No resources found' });
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
  });

  it('mostra loading enquanto aguarda a listagem', async () => {
    let finish: ((value: Response) => void) | undefined;
    inventoryHttp(() => new Promise<Response>(resolve => { finish = resolve; }));
    renderApp();
    expect(await screen.findByText('Loading resources…')).toBeInTheDocument();
    finish?.(json(page([])));
    await screen.findByRole('heading', { name: 'No resources found' });
  });

  it('limpa a sessão quando a API devolve 401', async () => {
    inventoryHttp(() => failure(401, 'unauthenticated'));
    renderApp();
    await screen.findByRole('heading', { name: 'Sign in' });
    expect(screen.getByRole('alert')).toHaveTextContent('session has ended');
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('mostra acesso negado para 403 sem inventar uma lista vazia', async () => {
    inventoryHttp(() => failure(403, 'forbidden'));
    renderApp();
    expect(await screen.findByRole('alert')).toHaveTextContent('You do not have permission');
    expect(screen.queryByText('No resources found')).not.toBeInTheDocument();
  });

  it('trata falha de rede na listagem e repete só quando solicitado', async () => {
    let available = false;
    const fetchMock = inventoryHttp(() => available ? json(page()) : Promise.reject(new TypeError('network')));
    renderApp();
    expect(await screen.findByRole('alert')).toHaveTextContent('reach the server');
    expect(fetchMock).toHaveBeenCalledTimes(3);
    available = true;
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await screen.findByRole('link', { name: /Router do laboratório/ });
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it.each([403, 404, 500])('detalhe trata HTTP %s', async status => {
    inventoryHttp(() => failure(status, status === 404 ? 'not_found' : 'forbidden'));
    renderApp('/inventory/' + resource.id);
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(status === 404 ? 'not found' : status === 403 ? 'You do not have permission' : 'unavailable');
    expect(screen.queryByText(resource.description!)).not.toBeInTheDocument();
    expect(screen.queryByText(/Texto interno/)).not.toBeInTheDocument();
  });

  it('mostra atributos, datas e valores ausentes sem interpretar HTML', async () => {
    inventoryHttp(() => json({ ...resource, description: '<script>não executar</script>',
      attributes: { note: '<img src=x onerror=alert(1)>', nested: { value: 5 } } }));
    renderApp('/inventory/' + resource.id);
    await screen.findByRole('heading', { name: resource.display_name });
    expect(screen.getByText('<script>não executar</script>')).toBeInTheDocument();
    expect(document.querySelector('main script')).toBeNull();
    expect(document.querySelector('main img')).toBeNull();
    expect(screen.getByText(/"nested"/)).toBeInTheDocument();
    expect(screen.getByText('Unavailable')).toBeInTheDocument();
    expect(screen.getByText('Created at')).toBeInTheDocument();
  });

  it('recusa uma resposta de inventário incompatível', async () => {
    inventoryHttp(() => json({ items: [{}], total: 1, page: 1, per_page: 50 }));
    renderApp();
    expect(await screen.findByRole('alert')).toHaveTextContent('unexpected response');
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('mostra tipos desconhecidos como texto, mesmo com nomes de propriedades herdadas', async () => {
    inventoryHttp(() => json(page([{ ...resource, resource_type: 'constructor' }])));
    renderApp();
    expect(await screen.findByRole('cell', { name: 'constructor' })).toBeInTheDocument();
  });

  it('mostra as áreas operacionais e reserva Administração ao administrador', async () => {
    mockHttp();
    renderApp();
    await screen.findByRole('heading', { name: 'Inventory' });
    expect(screen.getByRole('link', { name: 'Monitoring' })).toHaveAttribute('href', '/monitoring');
    expect(screen.getByRole('link', { name: 'Alerts and Events' })).toHaveAttribute('href', '/alerts');
    expect(screen.queryByRole('link', { name: 'Administration' })).not.toBeInTheDocument();
  });

  it('cancela a consulta anterior quando os filtros mudam', async () => {
    const signals: (AbortSignal | null | undefined)[] = [];
    inventoryHttp((url, options) => {
      signals.push(options.signal);
      if (url.searchParams.get('resource_type')) return json(page([]));
      return new Promise<Response>(() => {});
    });
    renderApp();
    await screen.findByText('Loading resources…');
    await userEvent.selectOptions(screen.getByLabelText('Resource type'), 'service');
    await screen.findByRole('heading', { name: 'No resources found' });
    expect(signals[0]?.aborted).toBe(true);
  });

  it.each(['sucesso', 'erro'] as const)('mantém os resultados atuais após %s tardio do pedido anterior', async outcome => {
    let finishOld!: (value: Response) => void;
    let failOld!: (reason: Error) => void;
    let finishCurrent!: (value: Response) => void;
    let oldSignal: AbortSignal | null | undefined;
    const oldResponse = new Promise<Response>((resolve, reject) => {
      finishOld = resolve;
      failOld = reject;
    });
    const currentResponse = new Promise<Response>(resolve => { finishCurrent = resolve; });
    const currentResource = { ...resource, id: '35ac1e56-f429-41ca-b357-4bac757daf91',
      display_name: 'Serviço atual', resource_type: 'service' };
    inventoryHttp((url, options) => {
      if (url.searchParams.get('resource_type') === 'service') return currentResponse;
      oldSignal = options.signal;
      // Deliberately ignore cancellation so the old request can still complete.
      return oldResponse;
    });

    renderApp();
    await screen.findByText('Loading resources…');
    await waitFor(() => expect(oldSignal?.aborted).toBe(false));
    await userEvent.selectOptions(screen.getByLabelText('Resource type'), 'service');
    expect(oldSignal?.aborted).toBe(true);

    await act(async () => { finishCurrent(json(page([currentResource]))); });
    expect(screen.getByRole('link', { name: /Serviço atual/ })).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();

    await act(async () => {
      if (outcome === 'sucesso') finishOld(json(page([resource], { total: 51 })));
      else failOld(new TypeError('Falha do pedido antigo'));
    });
    expect(screen.getByRole('link', { name: /Serviço atual/ })).toBeInTheDocument();
    expect(screen.getByText(currentResource.id)).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /Router do laboratório/ })).not.toBeInTheDocument();
    expect(screen.queryByText(resource.id)).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.queryByText('Loading resources…')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Resource type')).toHaveValue('service');
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
  });
});
