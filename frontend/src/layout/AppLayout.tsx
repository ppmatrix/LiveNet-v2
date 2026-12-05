import { NavLink, Outlet, useLocation } from 'react-router';
import { useSession } from '../auth/SessionProvider';
import { ErrorNotice } from '../components/Feedback';

const areaNames: Record<string, string> = { monitoring: 'Monitoring', discovery: 'Discovery', alerts: 'Alerts and Events', admin: 'Administration' };

export function AppLayout() {
  const { session, pending, logout } = useSession();
  const area = useLocation().pathname.split('/')[1];
  const areaName = areaNames[area ?? ''] ?? 'Inventory';
  return <div className="app-shell">
    <a className="skip-link" href="#main-content">Skip to content</a>
    <aside className="sidebar">
      <div className="brand"><span className="brand-mark" aria-hidden="true">L</span>LiveNet<span className="version">v2</span></div>
      <p className="nav-label">WORKSPACE</p>
      <nav aria-label="Main navigation">
        <NavLink to="/inventory"><span aria-hidden="true">▦</span> Inventory</NavLink>
        <NavLink to="/discovery"><span aria-hidden="true">⌕</span> Discovery</NavLink>
        <NavLink to="/monitoring">Monitoring</NavLink>
        <NavLink to="/alerts">Alerts and Events</NavLink>
        {session.user?.roles.includes('security_admin') && <NavLink to="/admin">Administration</NavLink>}
      </nav>
      <div className="sidebar-footer">LiveNet v2<span>Infrastructure management</span></div>
    </aside>
    <div className="workspace">
      <header className="topbar"><span className="workspace-name">Workspace <span>/</span> {areaName}</span>
        <div className="account"><span className="avatar" aria-hidden="true">{session.user?.login.charAt(0).toUpperCase()}</span>
          <span className="account-name">{session.user?.login}</span>
          <button className="button button-secondary button-small" onClick={() => { void logout(); }} disabled={pending}>
            {pending ? 'Signing out…' : 'Sign out'}</button></div>
      </header>
      <main id="main-content" className="main-content" tabIndex={-1}>
        {session.error && <ErrorNotice message={session.error} />}
        <Outlet />
      </main>
      <footer className="workspace-footer">LiveNet v2 <span>Infrastructure inventory</span></footer>
    </div>
  </div>;
}
