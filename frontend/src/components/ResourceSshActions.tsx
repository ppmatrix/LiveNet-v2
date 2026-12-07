import { Icon } from './Icon';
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
  if (!SSH_ALIAS.test(alias)) return <span>Check the SSH alias.</span>;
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
      setFeedback('Command copied.');
    } catch {
      setFeedback('Select the command and copy it manually.');
    }
  }

  return <>
    <code>{command}</code>
    <div className="page-actions">
      <button type="button" className="button button-secondary" onClick={() => void copy()}><Icon name="copy" /> Copy command</button>
      {windows && enabled && <a className="button button-secondary" href={'livenet-ssh:' + alias}><Icon name="terminal" /> Open SSH</a>}
    </div>
    {windows && <details>
      <summary>Windows SSH launcher</summary>
      <label className="ssh-launcher-confirmation">
        <input type="checkbox" checked={enabled} onChange={event => setLauncher(event.target.checked)} />
        I have installed the launcher on this computer.
      </label>
    </details>}
    {feedback && <p role="status">{feedback}</p>}
  </>;
}
