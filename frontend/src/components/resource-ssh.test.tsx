import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ResourceSshActions } from './ResourceSshActions';

const preference = 'livenet.windows-ssh-launcher';

afterEach(() => {
  cleanup();
  localStorage.removeItem(preference);
  vi.restoreAllMocks();
});

function windows() {
  vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue('Mozilla/5.0 (Windows NT 10.0; Win64; x64)');
}

describe('Ações SSH na ficha', () => {
  it('mantém a cópia e só oferece a ligação após confirmação local no Windows', async () => {
    windows();
    const interaction = userEvent.setup();
    const view = render(<ResourceSshActions alias="pve02_Admin.lan" />);
    expect(screen.queryByRole('link', { name: 'Open SSH' })).not.toBeInTheDocument();
    await interaction.click(screen.getByRole('button', { name: 'Copy command' }));
    expect(await navigator.clipboard.readText()).toBe('ssh pve02_Admin.lan');
    await interaction.click(screen.getByText('Windows SSH launcher'));
    await interaction.click(screen.getByRole('checkbox', { name: 'I have installed the launcher on this computer.' }));
    expect(screen.getByRole('link', { name: 'Open SSH' })).toHaveAttribute('href', 'livenet-ssh:pve02_Admin.lan');
    view.unmount();
    render(<ResourceSshActions alias="new-host" />);
    expect(screen.getByRole('link', { name: 'Open SSH' })).toHaveAttribute('href', 'livenet-ssh:new-host');
    await interaction.click(screen.getByText('Windows SSH launcher'));
    await interaction.click(screen.getByRole('checkbox', { name: 'I have installed the launcher on this computer.' }));
    expect(screen.queryByRole('link', { name: 'Open SSH' })).not.toBeInTheDocument();
    expect(localStorage.getItem(preference)).toBeNull();
  });

  it('oferece apenas a cópia fora do Windows', () => {
    vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue('Mozilla/5.0 (X11; Linux x86_64)');
    localStorage.setItem(preference, 'enabled');
    render(<ResourceSshActions alias="pve02" />);
    expect(screen.getByRole('button', { name: 'Copy command' })).toBeVisible();
    expect(screen.queryByRole('link', { name: 'Open SSH' })).not.toBeInTheDocument();
  });

  it.each(['-F', 'pve02 -v', 'pve02%20-F', 'pve02;id', 'ssh://pve02', 'user@pve02', 'pve02\n'])(
    'recusa o alias inválido %j mesmo com o lançador ativo',
    (alias) => {
      windows();
      localStorage.setItem(preference, 'enabled');
      render(<ResourceSshActions alias={alias} />);
      expect(screen.getByText('Check the SSH alias.')).toBeVisible();
      expect(screen.queryByRole('link', { name: 'Open SSH' })).not.toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Copy command' })).not.toBeInTheDocument();
    },
  );
});
