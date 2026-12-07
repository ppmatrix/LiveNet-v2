import { Navigate, Outlet, useLocation } from 'react-router';
import { ErrorNotice, Loading } from '../components/Feedback';
import { useSession } from './SessionProvider';

export function RequireSession() {
  const { session, retry } = useSession();
  const location = useLocation();
  if (session.status === 'loading') return <main className="session-gate"><Loading label="Checking session…" /></main>;
  if (session.status === 'error') return <main className="session-gate">
    <h1>Could not verify the session</h1>
    <ErrorNotice message={session.error || 'Service unavailable.'} retry={retry} />
  </main>;
  if (session.status === 'signed_out') return <Navigate to="/login" replace />;
  if (session.status === 'unauthenticated') {
    return <Navigate to="/login" replace state={{ from: location.pathname + location.search + location.hash }} />;
  }
  return <Outlet />;
}
