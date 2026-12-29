import React, { useEffect, useState } from 'react';
import { NavLink, Outlet, useNavigate } from 'react-router-dom';
import {
  Bug,
  FolderTree,
  GitBranch,
  GitPullRequest,
  LayoutDashboard,
  Loader2,
  Menu,
  MessageSquareCode,
  Search,
  Settings,
  Sparkles,
  X,
} from 'lucide-react';
import { useRepo } from '../hooks/useRepoContext';
import { Badge, ErrorBanner } from '../components/ui';

const NAV_ITEMS = [
  { to: '/dashboard', label: 'Overview', icon: LayoutDashboard },
  { to: '/explorer', label: 'File Explorer', icon: FolderTree },
  { to: '/explain', label: 'Code Explainer', icon: Sparkles },
  { to: '/bugs', label: 'Bug Detection', icon: Bug },
  { to: '/contributions', label: 'Contributions', icon: GitPullRequest },
  { to: '/chat', label: 'Repo Chat', icon: MessageSquareCode },
  { to: '/settings', label: 'Settings & Irys', icon: Settings },
];

export function DashboardLayout() {
  const { analysis, repoUrl, analyzing, error, clearError, analyze, integrations } = useRepo();
  const [inputUrl, setInputUrl] = useState(repoUrl);
  const [mobileOpen, setMobileOpen] = useState(false);
  const navigate = useNavigate();

  useEffect(() => {
    setInputUrl(repoUrl);
  }, [repoUrl]);

  const handleAnalyze = async (e: React.FormEvent) => {
    e.preventDefault();
    const res = await analyze(inputUrl);
    if (res) {
      setInputUrl(res.metadata.url);
    }
  };

  const sidebarContent = (
    <div className="flex h-full flex-col">
      <div className="flex h-14 items-center justify-between border-b border-[#30363d] px-4">
        <button
          type="button"
          onClick={() => navigate('/')}
          className="flex items-center gap-2.5 text-left"
        >
          <div className="flex h-7 w-7 items-center justify-center rounded-md border border-[#30363d] bg-[#0d1117] text-[#58a6ff]">
            <GitBranch className="h-4 w-4" />
          </div>
          <span className="text-sm font-semibold tracking-tight text-[#e6edf3]">RepoMind</span>
        </button>
        <button
          type="button"
          className="rounded p-1 text-[#8b949e] hover:bg-[#21262d] hover:text-[#e6edf3] lg:hidden"
          onClick={() => setMobileOpen(false)}
          aria-label="Close sidebar"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      {/* Active repo card */}
      <div className="border-b border-[#30363d] p-3">
        <div className="text-[11px] font-medium uppercase tracking-wider text-[#6e7681]">
          Active repository
        </div>
        {analysis ? (
          <div className="mt-1.5 rounded-md border border-[#30363d] bg-[#0d1117] px-2.5 py-2">
            <div className="truncate font-mono text-xs font-medium text-[#58a6ff]">
              {analysis.metadata.full_name}
            </div>
            <div className="mt-1 flex items-center justify-between text-[11px] text-[#8b949e]">
              <span>{analysis.metadata.language || 'Mixed'}</span>
              <span>Blackboard #{analysis.blackboard_summary.iteration}</span>
            </div>
          </div>
        ) : (
          <p className="mt-1.5 text-xs text-[#8b949e]">No repository loaded yet.</p>
        )}
      </div>

      <nav className="flex-1 space-y-0.5 overflow-y-auto p-2.5">
        {NAV_ITEMS.map(({ to, label, icon: Icon }) => (
          <NavLink
            key={to}
            to={to}
            onClick={() => setMobileOpen(false)}
            className={({ isActive }) =>
              `flex items-center gap-2.5 rounded-md px-3 py-2 text-sm font-medium transition-colors ${
                isActive
                  ? 'bg-[#21262d] text-[#e6edf3] border border-[#30363d]'
                  : 'text-[#8b949e] border border-transparent hover:bg-[#1c2128] hover:text-[#e6edf3]'
              }`
            }
          >
            <Icon className="h-4 w-4 shrink-0" />
            <span>{label}</span>
          </NavLink>
        ))}
      </nav>

      {/* Bottom status */}
      <div className="border-t border-[#30363d] p-3 text-xs">
        <div className="flex items-center justify-between text-[#8b949e]">
          <span>AI Engine</span>
          <Badge
            tone={
              integrations?.provider_mode === 'live_llm'
                ? 'success'
                : integrations?.provider_mode === 'awaiting_credentials'
                  ? 'warning'
                  : 'default'
            }
          >
            {integrations?.active_provider || 'local'}
          </Badge>
        </div>
        <div className="mt-1.5 flex items-center justify-between text-[#8b949e]">
          <span>Swarm State</span>
          <span className="font-mono text-[11px] text-[#c9d1d9]">
            {integrations?.state_backend === 'supabase' ? 'supabase' : 'blackboard'}
          </span>
        </div>
      </div>
    </div>
  );

  return (
    <div className="flex min-h-screen bg-[#0d1117] text-[#e6edf3]">
      {/* Desktop sidebar */}
      <aside className="hidden w-64 shrink-0 border-r border-[#30363d] bg-[#161b22] lg:block">
        <div className="sticky top-0 h-screen">{sidebarContent}</div>
      </aside>

      {/* Mobile drawer */}
      {mobileOpen && (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <div
            className="fixed inset-0 bg-black/60"
            onClick={() => setMobileOpen(false)}
          />
          <aside className="relative z-10 w-64 border-r border-[#30363d] bg-[#161b22]">
            {sidebarContent}
          </aside>
        </div>
      )}

      {/* Main area */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex h-14 items-center gap-3 border-b border-[#30363d] bg-[#0d1117]/95 px-4 backdrop-blur-xs">
          <button
            type="button"
            onClick={() => setMobileOpen(true)}
            className="rounded-md border border-[#30363d] bg-[#161b22] p-1.5 text-[#8b949e] hover:text-[#e6edf3] lg:hidden"
            aria-label="Open navigation"
          >
            <Menu className="h-4 w-4" />
          </button>

          <form onSubmit={handleAnalyze} className="flex flex-1 items-center gap-2 max-w-2xl">
            <div className="relative flex-1">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-[#6e7681]" />
              <input
                type="text"
                value={inputUrl}
                onChange={(e) => setInputUrl(e.target.value)}
                placeholder="https://github.com/owner/repo or owner/repo"
                className="w-full rounded-md border border-[#30363d] bg-[#161b22] py-1.5 pl-9 pr-3 font-mono text-xs text-[#e6edf3] placeholder-[#6e7681] focus:border-[#58a6ff] focus:outline-none"
              />
            </div>
            <button
              type="submit"
              disabled={analyzing}
              className="inline-flex shrink-0 items-center gap-1.5 rounded-md border border-[#3fb950]/40 bg-[#238636] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#2ea043] disabled:opacity-60"
            >
              {analyzing && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
              {analyzing ? 'Analyzing…' : 'Analyze'}
            </button>
          </form>

          <div className="ml-auto hidden items-center gap-2 sm:flex">
            {analysis && (
              <a
                href={analysis.metadata.url}
                target="_blank"
                rel="noreferrer"
                className="rounded-md border border-[#30363d] bg-[#161b22] px-2.5 py-1 text-xs text-[#8b949e] hover:border-[#58a6ff] hover:text-[#e6edf3]"
              >
                GitHub ↗
              </a>
            )}
          </div>
        </header>

        <main className="mx-auto w-full max-w-7xl flex-1 px-4 py-6 sm:px-6">
          {error && (
            <div className="mb-5">
              <ErrorBanner message={error} onDismiss={clearError} />
            </div>
          )}
          <Outlet />
        </main>
      </div>
    </div>
  );
}
