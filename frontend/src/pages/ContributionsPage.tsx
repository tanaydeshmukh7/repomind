import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  CheckCircle2,
  ExternalLink,
  GitPullRequest,
  Lightbulb,
  MessageSquare,
  RefreshCw,
} from 'lucide-react';
import { useRepo } from '../hooks/useRepoContext';
import { api } from '../services/api';
import {
  Badge,
  Button,
  Card,
  CardHeader,
  EmptyState,
  ErrorBanner,
  LoadingBlock,
  VerificationBadge,
} from '../components/ui';

export function ContributionsPage() {
  const { analysis, repoUrl, contributions, setContributions } = useRepo();
  const navigate = useNavigate();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<'all' | 'beginner'>('beginner');

  const load = async (forceRefresh = false) => {
    if (!analysis) return;
    setLoading(true);
    setError(null);
    try {
      const data = await api.getContributions(repoUrl || analysis.metadata.url, forceRefresh);
      setContributions(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load GitHub issues.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (analysis && !contributions) {
      load(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [analysis?.metadata.repo_key]);

  if (!analysis) {
    return (
      <EmptyState
        icon={<GitPullRequest className="h-5 w-5" />}
        title="Analyze a repository first"
        description="Load a public GitHub repository to discover live open issues, beginner-friendly tasks, and a tailored contribution roadmap."
        action={
          <Button variant="primary" onClick={() => navigate('/dashboard')}>
            Go to Overview
          </Button>
        }
      />
    );
  }

  const displayedIssues =
    tab === 'beginner'
      ? contributions?.beginner_friendly_issues || []
      : contributions?.issues || [];

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-[#e6edf3]">Contribution Opportunities</h1>
          <p className="text-xs text-[#8b949e]">
            Live open issues from <code className="font-mono text-[#58a6ff]">{analysis.metadata.full_name}</code> paired with structural recommendations from <code className="font-mono text-[#3fb950]">ContributionRecommendationAgent</code>.
          </p>
        </div>
        <Button variant="secondary" size="sm" onClick={() => load(true)} disabled={loading}>
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
          Refresh Issues
        </Button>
      </div>

      {error && <ErrorBanner message={error} onDismiss={() => setError(null)} />}

      {loading && !contributions && (
        <LoadingBlock label="Fetching live GitHub issues and generating contribution roadmap…" />
      )}

      {contributions && (
        <>
          {/* 3-step roadmap */}
          <Card>
            <CardHeader
              title="Contribution Roadmap"
              subtitle={`Structured onboarding path · Blackboard #${contributions.blackboard_iteration}`}
            />
            <div className="grid grid-cols-1 gap-4 p-4 md:grid-cols-3">
              {contributions.roadmap.map((step) => (
                <div
                  key={step.step}
                  className="min-w-0 rounded-lg border border-[#30363d] bg-[#0d1117] p-4"
                >
                  <div className="flex items-center justify-between gap-2">
                    <Badge tone="accent">Step {step.step}</Badge>
                    <span className="text-[11px] text-[#6e7681]">{step.estimated_effort}</span>
                  </div>
                  <h3 className="mt-2.5 text-sm font-semibold text-[#e6edf3]">{step.title}</h3>
                  <p className="mt-1 break-words text-xs leading-relaxed text-[#8b949e]">{step.description}</p>
                  <ul className="mt-3 space-y-1.5 text-xs text-[#c9d1d9]">
                    {step.action_items.map((item, i) => (
                      <li key={i} className="flex items-start gap-1.5">
                        <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[#3fb950]" />
                        <span className="min-w-0 break-words [overflow-wrap:anywhere]">{item}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
          </Card>

          {/* GitHub Issues */}
          <Card>
            <CardHeader
              title="GitHub Issues"
              subtitle={`${contributions.issues.length} open issues fetched (${contributions.beginner_friendly_issues.length} labeled beginner-friendly)`}
              action={
                <div className="flex rounded-md border border-[#30363d] bg-[#0d1117] p-0.5 text-xs">
                  <button
                    type="button"
                    onClick={() => setTab('beginner')}
                    className={`rounded px-2.5 py-1 font-medium ${
                      tab === 'beginner'
                        ? 'bg-[#21262d] text-[#3fb950]'
                        : 'text-[#8b949e] hover:text-[#e6edf3]'
                    }`}
                  >
                    Beginner-friendly ({contributions.beginner_friendly_issues.length})
                  </button>
                  <button
                    type="button"
                    onClick={() => setTab('all')}
                    className={`rounded px-2.5 py-1 font-medium ${
                      tab === 'all'
                        ? 'bg-[#21262d] text-[#e6edf3]'
                        : 'text-[#8b949e] hover:text-[#e6edf3]'
                    }`}
                  >
                    All open ({contributions.issues.length})
                  </button>
                </div>
              }
            />
            <div className="divide-y divide-[#21262d]">
              {displayedIssues.length === 0 ? (
                <div className="p-8 text-center text-xs text-[#8b949e]">
                  {tab === 'beginner'
                    ? 'No open issues explicitly match beginner labels. Switch to "All open" to browse recent issues.'
                    : 'No open issues found in this repository.'}
                </div>
              ) : (
                displayedIssues.map((issue) => (
                  <div key={issue.number} className="p-4 hover:bg-[#1c2128]/50">
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div className="min-w-0 flex-1">
                        <a
                          href={issue.html_url}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-1.5 text-sm font-medium text-[#e6edf3] hover:text-[#58a6ff]"
                        >
                          <span className="font-mono text-[#8b949e]">#{issue.number}</span>
                          <span>{issue.title}</span>
                          <ExternalLink className="h-3 w-3 shrink-0 text-[#6e7681]" />
                        </a>
                        {issue.body_preview && (
                          <p className="mt-1 line-clamp-2 text-xs text-[#8b949e]">
                            {issue.body_preview}
                          </p>
                        )}
                        <div className="mt-2 flex flex-wrap items-center gap-1.5">
                          {issue.is_beginner_friendly && (
                            <Badge tone="success">Good first candidate</Badge>
                          )}
                          {issue.labels.slice(0, 5).map((lbl) => (
                            <Badge key={lbl} tone="default">
                              {lbl}
                            </Badge>
                          ))}
                        </div>
                      </div>
                      <div className="flex shrink-0 items-center gap-2 text-xs text-[#8b949e]">
                        <span className="inline-flex items-center gap-1">
                          <MessageSquare className="h-3.5 w-3.5" />
                          {issue.comments}
                        </span>
                      </div>
                    </div>
                  </div>
                ))
              )}
            </div>
          </Card>

          {/* Suggested improvements */}
          <Card>
            <CardHeader
              title={
                <span className="inline-flex items-center gap-1.5">
                  <Lightbulb className="h-4 w-4 text-[#e3b341]" />
                  Recommended Repository Improvements
                </span>
              }
              subtitle="Grounded in missing CI, docs, test density, and repo structure"
            />
            <div className="grid grid-cols-1 gap-3 p-4 md:grid-cols-2">
              {contributions.recommendations.map((idea, idx) => (
                <div
                  key={idx}
                  className="rounded-lg border border-[#30363d] bg-[#0d1117] p-4"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge tone="accent">{idea.category}</Badge>
                      <Badge
                        tone={
                          idea.difficulty === 'beginner'
                            ? 'success'
                            : idea.difficulty === 'intermediate'
                              ? 'warning'
                              : 'danger'
                        }
                      >
                        {idea.difficulty}
                      </Badge>
                    </div>
                    <VerificationBadge status={idea.verification_status} />
                  </div>
                  <h4 className="mt-2.5 text-sm font-semibold text-[#e6edf3]">{idea.title}</h4>
                  <p className="mt-1 text-xs leading-relaxed text-[#8b949e]">{idea.rationale}</p>
                  {idea.target_files.length > 0 && (
                    <div className="mt-2.5 flex flex-wrap gap-1.5">
                      {idea.target_files.map((tf) => (
                        <span
                          key={tf}
                          className="rounded border border-[#30363d] bg-[#161b22] px-2 py-0.5 font-mono text-[11px] text-[#c9d1d9]"
                        >
                          {tf}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              ))}
            </div>
          </Card>
        </>
      )}
    </div>
  );
}
