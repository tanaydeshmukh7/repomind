import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  ArrowRight,
  Bug,
  FolderTree,
  GitBranch,
  GitPullRequest,
  Layers,
  Loader2,
  MessageSquareCode,
  Search,
  Sparkles,
} from 'lucide-react';
import { useRepo } from '../hooks/useRepoContext';
import { Badge, Card, ErrorBanner } from '../components/ui';

const EXAMPLE_REPOS = [
  'https://github.com/fastapi/fastapi',
  'https://github.com/expressjs/express',
  'https://github.com/pallets/flask',
];

const FEATURES = [
  {
    icon: FolderTree,
    title: 'Repository & Architecture Analyzer',
    desc: 'Fetch live GitHub metadata, README, full directory tree, language breakdown, and inferred architectural layers.',
  },
  {
    icon: Sparkles,
    title: 'AI Code Explainer',
    desc: 'Inspect any file or function in beginner-friendly or advanced mode with imports, execution flow, and symbol extraction.',
  },
  {
    icon: Bug,
    title: 'Bug & Quality Detection',
    desc: 'Run deterministic AST & static security checks clearly separated from AI or heuristic suggestions.',
  },
  {
    icon: GitPullRequest,
    title: 'Contribution Finder',
    desc: 'Discover real open GitHub issues, beginner-friendly tags, structural improvements, and a 3-step PR roadmap.',
  },
  {
    icon: MessageSquareCode,
    title: 'Grounded Repository Chat',
    desc: 'Ask questions backed by fetched source files, clickable citations, code excerpts, and agent traces.',
  },
  {
    icon: Layers,
    title: 'Stateful Swarm Blackboard',
    desc: 'Persistent typed agent state modeled on open-source Irys Stateful Swarms avoids re-analyzing unchanged files.',
  },
];

const SWARM_AGENTS = [
  'RepositoryResearchAgent',
  'CodeAnalysisAgent',
  'BugDetectionAgent',
  'ContributionRecommendationAgent',
  'ResponseSynthesisAgent',
];

export function LandingPage() {
  const { analyze, analyzing, error, clearError, recentRepos } = useRepo();
  const [url, setUrl] = useState('');
  const navigate = useNavigate();

  const submitUrl = async (target: string) => {
    const res = await analyze(target);
    if (res) {
      navigate('/dashboard');
    }
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    submitUrl(url);
  };

  return (
    <div className="min-h-screen bg-[#0d1117] text-[#e6edf3]">
      {/* Header */}
      <header className="border-b border-[#30363d] bg-[#0d1117]">
        <div className="mx-auto flex h-14 max-w-6xl items-center justify-between px-4 sm:px-6">
          <div className="flex items-center gap-2.5">
            <div className="flex h-7 w-7 items-center justify-center rounded-md border border-[#30363d] bg-[#161b22] text-[#58a6ff]">
              <GitBranch className="h-4 w-4" />
            </div>
            <span className="text-sm font-semibold tracking-tight">RepoMind</span>
            <Badge tone="default" className="hidden sm:inline-flex">
              Hackathon Build
            </Badge>
          </div>
          <nav className="flex items-center gap-3 text-xs">
            <button
              type="button"
              onClick={() => navigate('/dashboard')}
              className="rounded-md border border-[#30363d] bg-[#161b22] px-3 py-1.5 font-medium text-[#c9d1d9] hover:border-[#58a6ff] hover:text-[#e6edf3]"
            >
              Open Dashboard
            </button>
            <button
              type="button"
              onClick={() => navigate('/settings')}
              className="text-[#8b949e] hover:text-[#e6edf3]"
            >
              Integrations
            </button>
          </nav>
        </div>
      </header>

      {/* Hero */}
      <section className="mx-auto max-w-6xl px-4 pb-16 pt-16 sm:px-6 sm:pt-24">
        <div className="mx-auto max-w-3xl text-center">
          <Badge tone="accent" className="mb-4">
            Real GitHub API · Multi-Agent Blackboard Architecture
          </Badge>
          <h1 className="text-3xl font-bold tracking-tight text-[#e6edf3] sm:text-5xl">
            Understand any codebase.
            <br />
            <span className="text-[#58a6ff]">Contribute with confidence.</span>
          </h1>
          <p className="mx-auto mt-4 max-w-2xl text-sm leading-relaxed text-[#8b949e] sm:text-base">
            Paste any public GitHub repository URL to map its architecture, explain files at your skill level,
            run static &amp; AI bug reviews, find beginner-friendly issues, and chat with grounded source references.
          </p>

          <form onSubmit={handleSubmit} className="mx-auto mt-8 max-w-2xl">
            <div className="flex flex-col gap-2.5 sm:flex-row">
              <div className="relative flex-1">
                <Search className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-[#6e7681]" />
                <input
                  type="text"
                  value={url}
                  onChange={(e) => setUrl(e.target.value)}
                  placeholder="https://github.com/owner/repository"
                  className="w-full rounded-md border border-[#30363d] bg-[#161b22] py-2.5 pl-10 pr-3 font-mono text-sm text-[#e6edf3] placeholder-[#6e7681] focus:border-[#58a6ff] focus:outline-none"
                />
              </div>
              <button
                type="submit"
                disabled={analyzing}
                className="inline-flex items-center justify-center gap-2 rounded-md border border-[#3fb950]/40 bg-[#238636] px-5 py-2.5 text-sm font-medium text-white hover:bg-[#2ea043] disabled:opacity-60"
              >
                {analyzing ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" />
                    Analyzing…
                  </>
                ) : (
                  <>
                    Analyze Repository
                    <ArrowRight className="h-4 w-4" />
                  </>
                )}
              </button>
            </div>
            {error && (
              <div className="mt-3 text-left">
                <ErrorBanner message={error} onDismiss={clearError} />
              </div>
            )}
          </form>

          <div className="mt-5 flex flex-wrap items-center justify-center gap-2 text-xs text-[#8b949e]">
            <span>Try live:</span>
            {(recentRepos.length > 0 ? recentRepos.slice(0, 3) : EXAMPLE_REPOS).map((repo) => (
              <button
                key={repo}
                type="button"
                disabled={analyzing}
                onClick={() => {
                  setUrl(repo);
                  submitUrl(repo);
                }}
                className="rounded-md border border-[#30363d] bg-[#161b22] px-2.5 py-1 font-mono text-[11px] text-[#c9d1d9] hover:border-[#58a6ff] hover:text-[#58a6ff] disabled:opacity-50"
              >
                {repo.replace('https://github.com/', '')}
              </button>
            ))}
          </div>
        </div>
      </section>

      {/* Feature Grid */}
      <section className="border-t border-[#21262d] bg-[#0d1117] py-14">
        <div className="mx-auto max-w-6xl px-4 sm:px-6">
          <div className="mb-8">
            <h2 className="text-xl font-semibold text-[#e6edf3]">Everything needed to onboard fast</h2>
            <p className="mt-1 text-sm text-[#8b949e]">
              No hardcoded demo data — every view reads live repository files, trees, and issues from GitHub.
            </p>
          </div>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {FEATURES.map(({ icon: Icon, title, desc }) => (
              <Card key={title} className="p-5">
                <div className="flex h-9 w-9 items-center justify-center rounded-md border border-[#30363d] bg-[#0d1117] text-[#58a6ff]">
                  <Icon className="h-4 w-4" />
                </div>
                <h3 className="mt-3.5 text-sm font-semibold text-[#e6edf3]">{title}</h3>
                <p className="mt-1.5 text-xs leading-relaxed text-[#8b949e]">{desc}</p>
              </Card>
            ))}
          </div>
        </div>
      </section>

      {/* Multi-agent architecture strip */}
      <section className="border-t border-[#21262d] py-14">
        <div className="mx-auto max-w-6xl px-4 sm:px-6">
          <Card className="p-6">
            <div className="flex flex-wrap items-start justify-between gap-4">
              <div className="max-w-2xl">
                <h2 className="text-lg font-semibold text-[#e6edf3]">
                  5-Agent Stateful Swarm Blackboard
                </h2>
                <p className="mt-1.5 text-xs leading-relaxed text-[#8b949e]">
                  Modeled on the open-source <span className="font-mono text-[#c9d1d9]">irys-stateful-swarms</span> blackboard pattern.
                  Agents exchange typed, provenance-tracked records and cache file analyses by Git blob SHA so unchanged files
                  are never re-analyzed. Hosted Irys AI API integration remains pluggable and explicitly marked unverified until official credentials are configured.
                </p>
              </div>
              <button
                type="button"
                onClick={() => navigate('/settings')}
                className="rounded-md border border-[#30363d] bg-[#21262d] px-3 py-1.5 text-xs font-medium text-[#c9d1d9] hover:border-[#58a6ff] hover:text-[#e6edf3]"
              >
                Inspect Integrations
              </button>
            </div>
            <div className="mt-5 flex flex-wrap gap-2">
              {SWARM_AGENTS.map((agent) => (
                <span
                  key={agent}
                  className="rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-1.5 font-mono text-xs text-[#3fb950]"
                >
                  {agent}
                </span>
              ))}
            </div>
          </Card>
        </div>
      </section>

      <footer className="border-t border-[#21262d] py-6 text-center text-xs text-[#6e7681]">
        RepoMind · Built with React, Tailwind CSS, FastAPI, GitHub REST API &amp; Stateful Swarm Blackboard.
      </footer>
    </div>
  );
}
