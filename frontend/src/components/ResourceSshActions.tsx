import { useState } from 'react';
import { SSH_ALIAS } from '../api/contracts';

const preference = 'livenet.windows-ssh-launcher';

export function ResourceSshActions({ alias }: { alias: string }) {
  const [feedback, setFeedback] = useState('');
  const windows = /\bWindows NT\b/.test(navigator.userAgent);
  const [enabled, setEnabled] = useState(() => {
    try {
      return localStorage.getItem(preference) === 'enabled';
    } catch {
      return false;
    }
  });
  if (!SSH_ALIAS.test(alias)) return <span>Alias por rever.</span>;
  const command = 'ssh ' + alias;

  function setLauncher(confirmed: boolean) {
    setEnabled(confirmed);
    try {
      if (confirmed) localStorage.setItem(preference, 'enabled');
      else localStorage.removeItem(preference);
    } catch {
      // The preference still applies while this view is open.
    }
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(command);
      setFeedback('Comando copiado.');
    } catch {
      setFeedback('Selecione o comando e copie-o manualmente.');
    }
  }

  return <>
    <code>{command}</code>
    <div className="page-actions">
      <button type="button" className="button button-secondary" onClick={() => void copy()}>Copiar comando</button>
      {windows && enabled && <a className="button button-secondary" href={'livenet-ssh:' + alias}>Abrir SSH</a>}
    </div>
    {windows && <details>
      <summary>Lançador SSH no Windows</summary>
      <label className="ssh-launcher-confirmation">
        <input type="checkbox" checked={enabled} onChange={event => setLauncher(event.target.checked)} />
        Já instalei o lançador neste computador.
      </label>
    </details>}
    {feedback && <p role="status">{feedback}</p>}
  </>;
}
