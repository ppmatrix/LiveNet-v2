import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { emptyDiscoveryHistory, failure, json, mockHttp, page, resource, user } from '../test/http';
import type { Handler } from '../test/http';
import { renderApp } from '../test/renderApp';

function editorHttp(handler: Handler) {
  return mockHttp((url, options) => {
    if (url.pathname.endsWith('/auth/me')) return json({ user: { ...user, roles: ['inventory_editor'] } });
    if (url.pathname.endsWith('/auth/csrf')) return json({ csrf_token: 'test-edit-csrf' });
    if(url.pathname.includes('/discovery/resources/')&&url.pathname.endsWith('/history'))return emptyDiscoveryHistory(url);
    return handler(url, options);
  });
}

describe('criação e edição de recursos', () => {
  it('cria, mostra o detalhe persistido, edita com versão e apresenta a lista atualizada', async () => {
    let saved = { ...resource };
    const writes: RequestInit[] = [];
    editorHttp((url, options) => {
      if (['POST', 'PATCH'].includes(options.method || '')) {
        writes.push(options);
        const body = JSON.parse(String(options.body));
        expect(options.headers).toMatchObject({ 'X-CSRF-Token': 'test-edit-csrf' });
        expect(options.credentials).toBe('include');
        if (options.method === 'PATCH') expect(body.row_version).toBe(1);
        else expect(body).not.toHaveProperty('row_version');
        saved = { ...saved, ...body, row_version: writes.length };
        return json(saved, options.method === 'POST' ? 201 : 200);
      }
      return json(url.pathname.endsWith('/resources') ? page([saved]) : saved);
    });
    renderApp();
    await userEvent.click(await screen.findByRole('link', { name: 'Add resource' }));
    expect(screen.getByText(/Enter the administrative details/)).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'Archived' })).not.toBeInTheDocument();
    await userEvent.type(screen.getByLabelText('Name'), 'Novo recurso UI');
    await userEvent.selectOptions(screen.getByLabelText('Resource type'), 'service');
    await userEvent.type(screen.getByLabelText('Description'), 'Description inicial');
    await userEvent.selectOptions(screen.getByLabelText('Administrative status'), 'maintenance');
    await userEvent.click(screen.getByRole('button', { name: 'Save resource' }));
    await screen.findByRole('heading', { name: 'Novo recurso UI' });
    expect(screen.getByText('Description inicial')).toBeInTheDocument();
    expect(screen.getByText('Service')).toHaveAttribute('data-kind', 'service');
    await userEvent.click(screen.getByRole('link', { name: 'Edit' }));
    expect(await screen.findByLabelText('Name')).toHaveValue('Novo recurso UI');
    await userEvent.clear(screen.getByLabelText('Name'));
    await userEvent.type(screen.getByLabelText('Name'), 'Resource UI editado');
    await userEvent.clear(screen.getByLabelText('Description'));
    await userEvent.selectOptions(screen.getByLabelText('Administrative status'), 'disabled');
    await userEvent.click(screen.getByRole('button', { name: 'Save resource' }));
    await screen.findByRole('heading', { name: 'Resource UI editado' });
    expect(screen.getByText('No description.')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('link', { name: '← Back to Inventory' }));
    await screen.findByRole('link', { name: /Resource UI editado/ });
    expect(screen.getByRole('cell', { name: 'Disabled' })).toBeInTheDocument();
    expect(screen.getByText('Service', { selector: 'span' })).toHaveAttribute('data-kind', 'service');
    expect(writes).toHaveLength(2);
  });

  it('edita e limpa notas e alias, e copia o comando local', async () => {
    const interaction = userEvent.setup();
    let saved = { ...resource };
    const http = editorHttp((_, options) => {
      if (options.method === 'PATCH') {
        const { row_version, ...changes } = JSON.parse(String(options.body));
        saved = { ...saved, ...changes, row_version: row_version + 1 };
      }
      return json(saved);
    });
    renderApp('/inventory/' + resource.id);
    await screen.findByText('Sem notas.');
    await interaction.click(screen.getByRole('link', { name: 'Edit' }));
    expect(await screen.findByLabelText('Notes')).toHaveValue('');
    await interaction.type(screen.getByLabelText('Notes'), 'Primeira linha{enter}Segunda linha');
    await interaction.type(screen.getByLabelText('SSH alias'), 'ssh -F');
    await interaction.click(screen.getByRole('button', { name: 'Save resource' }));
    expect(screen.getByLabelText('SSH alias')).toHaveAttribute('aria-invalid', 'true');
    expect(http.mock.calls.some(([, options]) => options?.method === 'PATCH')).toBe(false);
    await interaction.clear(screen.getByLabelText('SSH alias'));
    await interaction.type(screen.getByLabelText('SSH alias'), 'pve02-admin');
    await interaction.click(screen.getByRole('button', { name: 'Save resource' }));
    expect(await screen.findByText('Primeira linha Segunda linha', { selector: 'dd' })).toBeVisible();
    expect(screen.getByText('ssh pve02-admin')).toBeVisible();
    await interaction.click(screen.getByRole('button', { name: 'Copy command' }));
    expect(await navigator.clipboard.readText()).toBe('ssh pve02-admin');
    expect(await screen.findByText('Command copied.')).toBeVisible();
    await interaction.click(screen.getByRole('link', { name: 'Edit' }));
    expect(await screen.findByLabelText('Notes')).toHaveValue('Primeira linha\nSegunda linha');
    await interaction.clear(screen.getByLabelText('Notes'));
    await interaction.clear(screen.getByLabelText('SSH alias'));
    await interaction.click(screen.getByRole('button', { name: 'Save resource' }));
    expect(await screen.findByText('Sem notas.')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Copy command' })).not.toBeInTheDocument();
  });

  it('valida nome vazio sem enviar e permite cancelar', async () => {
    const http = editorHttp(() => json(page()));
    renderApp('/inventory/new');
    await userEvent.click(await screen.findByRole('button', { name: 'Save resource' }));
    expect(screen.getByRole('alert')).toHaveTextContent('between 1 and 255');
    expect(screen.getByLabelText('Name')).toHaveAttribute('aria-invalid', 'true');
    expect(http.mock.calls.every(call => call[1]?.method === 'GET')).toBe(true);
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await screen.findByRole('heading', { name: 'Inventory' });
  });

  it('mantém todos os valores após erro de validação e permite corrigir', async () => {
    let writes = 0;
    editorHttp((_, options) => {
      if (options.method === 'POST') { writes++; return failure(400, 'invalid_request'); }
      return json(page());
    });
    renderApp('/inventory/new');
    await userEvent.type(await screen.findByLabelText('Name'), 'Conservar nome');
    await userEvent.type(screen.getByLabelText('Description'), 'Conservar descrição');
    await userEvent.selectOptions(screen.getByLabelText('Resource type'), 'cluster');
    await userEvent.selectOptions(screen.getByLabelText('Administrative status'), 'maintenance');
    await userEvent.click(screen.getByRole('button', { name: 'Save resource' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Check your entries');
    expect(screen.getByLabelText('Name')).toHaveValue('Conservar nome');
    expect(screen.getByLabelText('Description')).toHaveValue('Conservar descrição');
    expect(screen.getByLabelText('Resource type')).toHaveValue('cluster');
    expect(screen.getByLabelText('Administrative status')).toHaveValue('maintenance');
    expect(screen.getByRole('button', { name: 'Save resource' })).toBeEnabled();
    expect(writes).toBe(1);
  });

  it('impede submissões duplicadas durante a gravação', async () => {
    let finish!: (value: Response) => void;
    let writes = 0;
    editorHttp((_, options) => {
      if (options.method === 'POST') { writes++; return new Promise<Response>(resolve => { finish = resolve; }); }
      return json(resource);
    });
    renderApp('/inventory/new');
    await userEvent.type(await screen.findByLabelText('Name'), 'Uma única gravação');
    await userEvent.dblClick(screen.getByRole('button', { name: 'Save resource' }));
    expect(screen.getByRole('button', { name: 'Saving…' })).toBeDisabled();
    expect(screen.getByLabelText('Name')).toBeDisabled();
    expect(writes).toBe(1);
    await act(async () => { finish(json(resource, 201)); });
    await screen.findByRole('heading', { name: resource.display_name });
  });

  it('conflito conserva o rascunho, bloqueia nova gravação e permite consultar a versão atual', async () => {
    let writes = 0;
    editorHttp((_, options) => {
      if (options.method === 'PATCH') { writes++; return failure(409, 'version_conflict'); }
      return json({ ...resource, row_version: writes ? 2 : 1 });
    });
    renderApp('/inventory/' + resource.id + '/edit');
    await userEvent.clear(await screen.findByLabelText('Name'));
    await userEvent.type(screen.getByLabelText('Name'), 'O meu rascunho');
    await userEvent.click(screen.getByRole('button', { name: 'Save resource' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('changed while you were editing');
    expect(screen.getByLabelText('Name')).toHaveValue('O meu rascunho');
    expect(screen.getByRole('button', { name: 'Save resource' })).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await screen.findByRole('heading', { name: resource.display_name });
    expect(writes).toBe(1);
  });

  it('não repete uma criação de resultado incerto', async () => {
    let writes = 0;
    editorHttp((_, options) => {
      if (options.method === 'POST') { writes++; return Promise.reject(new TypeError('network')); }
      return json(page());
    });
    renderApp('/inventory/new');
    await userEvent.type(await screen.findByLabelText('Name'), 'Resultado incerto');
    await userEvent.click(screen.getByRole('button', { name: 'Save resource' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('confirm the result');
    expect(screen.getByLabelText('Name')).toHaveValue('Resultado incerto');
    expect(screen.getByRole('button', { name: 'Save resource' })).toBeDisabled();
    expect(writes).toBe(1);
  });

  it('reader não vê ações de escrita nem acede ao formulário por URL', async () => {
    mockHttp();
    const view = renderApp();
    await screen.findByRole('link', { name: /Router do laboratório/ });
    expect(screen.queryByRole('link', { name: 'Add resource' })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('link', { name: /Router do laboratório/ }));
    await screen.findByRole('heading', { name: resource.display_name });
    expect(screen.queryByRole('link', { name: 'Edit' })).not.toBeInTheDocument();
    view.unmount();
    renderApp('/inventory/' + resource.id + '/edit');
    expect(await screen.findByRole('alert')).toHaveTextContent('You do not have permission');
    expect(screen.queryByLabelText('Name')).not.toBeInTheDocument();
  });

  it('expira a sessão se a gravação devolver 401', async () => {
    editorHttp(() => failure(401, 'unauthenticated'));
    renderApp('/inventory/new');
    await userEvent.type(await screen.findByLabelText('Name'), 'Sessão terminada');
    await userEvent.click(screen.getByRole('button', { name: 'Save resource' }));
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Sign in' })).toBeInTheDocument());
  });

  it('preserva os valores se o backend retirar a permissão durante a edição', async () => {
    editorHttp((_, options) => options.method === 'PATCH' ? failure(403, 'forbidden') : json(resource));
    renderApp('/inventory/' + resource.id + '/edit');
    await userEvent.clear(await screen.findByLabelText('Name'));
    await userEvent.type(screen.getByLabelText('Name'), 'Valores preservados');
    await userEvent.click(screen.getByRole('button', { name: 'Save resource' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('You do not have permission');
    expect(screen.getByLabelText('Name')).toHaveValue('Valores preservados');
    expect(screen.queryByText('Texto interno')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeEnabled();
  });

  it('não disponibiliza edição de um recurso arquivado por URL', async () => {
    editorHttp(() => json({ ...resource, administrative_state: 'archived' }));
    renderApp('/inventory/' + resource.id + '/edit');
    expect(await screen.findByRole('alert')).toHaveTextContent('Archived');
    expect(screen.queryByRole('button', { name: 'Save resource' })).not.toBeInTheDocument();
  });
});
