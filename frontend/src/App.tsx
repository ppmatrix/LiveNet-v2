import { Icon } from './components/Icon';
import { Link, Navigate, Route, Routes } from 'react-router';
import { DiscoveryPage,DiscoveryJobPage,DiscoveryCandidatePage } from './pages/DiscoveryPage';
import { RequireSession } from './auth/RequireSession';
import { DashboardPage } from './pages/DashboardPage';
import { AppLayout } from './layout/AppLayout';
import { LoginPage } from './pages/LoginPage';
import { MonitoringPage } from './pages/MonitoringPage';
import { AlertsPage } from './pages/AlertsPage';
import { AdministrationPage } from './pages/AdministrationPage';
import { ResourceDetailPage } from './pages/ResourceDetailPage';
import { InventoryMapPage } from './pages/InventoryMapPage';
import { ProxmoxImportPage } from './pages/ProxmoxImportPage';
import { ResourcesPage } from './pages/ResourcesPage';
import { ResourceCreatePage, ResourceEditPage } from './pages/ResourceFormPage';

export function App() {
  return <Routes>
    <Route path="/login" element={<LoginPage />} />
    <Route element={<RequireSession />}>
      <Route element={<AppLayout />}>
        <Route index element={<Navigate to="/dashboard" replace />} />
        <Route path="/dashboard" element={<DashboardPage />} />
        <Route path="/discovery" element={<DiscoveryPage />} />
        <Route path="/discovery/jobs/:jobId" element={<DiscoveryJobPage />} />
        <Route path="/discovery/candidates/:candidateId" element={<DiscoveryCandidatePage />} />
        <Route path="/monitoring" element={<MonitoringPage />} />
        <Route path="/alerts" element={<AlertsPage />} />
        <Route path="/admin" element={<AdministrationPage />} />
        <Route path="/inventory" element={<ResourcesPage />} />
        <Route path="/inventory/proxmox" element={<ProxmoxImportPage />} />
        <Route path="/inventory/map" element={<InventoryMapPage />} />
        <Route path="/inventory/new" element={<ResourceCreatePage />} />
        <Route path="/inventory/:resourceId/edit" element={<ResourceEditPage />} />
        <Route path="/inventory/:resourceId" element={<ResourceDetailPage />} />
        <Route path="*" element={<><h1>Page not found</h1><p>This address is unavailable.</p><Link to="/inventory"><Icon name="back" /> Back to Inventory</Link></>} />
      </Route>
    </Route>
  </Routes>;
}
