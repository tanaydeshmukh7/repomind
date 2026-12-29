import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { RepoProvider } from './hooks/useRepoContext';
import { DashboardLayout } from './layouts/DashboardLayout';
import { LandingPage } from './pages/LandingPage';
import { DashboardPage } from './pages/DashboardPage';
import { ExplorerPage } from './pages/ExplorerPage';
import { ExplainPage } from './pages/ExplainPage';
import { BugsPage } from './pages/BugsPage';
import { ContributionsPage } from './pages/ContributionsPage';
import { ChatPage } from './pages/ChatPage';
import { SettingsPage } from './pages/SettingsPage';

export default function App() {
  return (
    <RepoProvider>
      <BrowserRouter>
        <Routes>
          <Route path="/" element={<LandingPage />} />
          <Route element={<DashboardLayout />}>
            <Route path="/dashboard" element={<DashboardPage />} />
            <Route path="/explorer" element={<ExplorerPage />} />
            <Route path="/explain" element={<ExplainPage />} />
            <Route path="/bugs" element={<BugsPage />} />
            <Route path="/contributions" element={<ContributionsPage />} />
            <Route path="/chat" element={<ChatPage />} />
            <Route path="/settings" element={<SettingsPage />} />
          </Route>
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </BrowserRouter>
    </RepoProvider>
  );
}
