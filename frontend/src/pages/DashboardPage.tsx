import { useNavigate } from 'react-router-dom';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import {
  AlertCircle,
  BookOpen,
  Calendar,
  Code2,
  ExternalLink,
  FolderGit2,
  GitFork,
  Layers,
  RefreshCw,
  Star,
} from 'lucide-react';
import { useRepo } from '../hooks/useRepoContext';
import { ArchitectureGraph } from '../components/ArchitectureGraph';
import {
  Badge,
  Button,
  Card,
  CardHeader,
  EmptyState,
  LoadingBlock,
  VerificationBadge,
  formatBytes,
  formatDate,
  formatNumber,
} from '../components/ui';

export function DashboardPage() {
  const { analysis, analyzing, analyze, setSelectedFile } = useRepo();
  const navigate = useNavigate();

  if (analyzing) {
    return <LoadingBlock label="Fetching repository metadata, README, tree, and running RepositoryResearchAgent…" />;
  }

  if (!analysis) {
    return (
      <EmptyState
        icon={<FolderGit2 className="h-5 w-5" />}
        title="No repository analyzed yet"
        description="Paste a public GitHub URL in the bar above to load real metadata, README documentation, file tree, and architecture."
        action={
          <div className="flex flex-wrap justify-center gap-2">
            <Button variant="primary" onClick={() => analyze('https://github.com/fastapi/fastapi')}>
              Analyze fastapi/fastapi
            </Button>
            <Button variant="secondary" onClick={() => analyze('https://github.com/pallets/flask')}>
              Analyze pallets/flask
            </Button>
          </div>
        }
      />
    );
  }

  const { metadata, stats, architecture, readme, research_brief, blackboard_summary } = analysis;

  const handleOpenFile = (path: string) => {
    setSelectedFile(path);
    navigate('/explorer');
  };

  return (
    <div className="space-y-6">
      {/* Repo header */}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="flex items-start gap-3.5">
          {metadata.avatar_url && (
            <img
              src={metadata.avatar_url}
              alt={metadata.owner}
              className="h-11 w-11 rounded-md border border-[#30363d] bg-[#161b22]"
            />
          )}
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="font-mono text-xl font-semibold text-[#e6edf3]">
                {metadata.full_name}
              </h1>
              {metadata.language && <Badge tone="accent">{metadata.language}</Badge>}
              {metadata.license && <Badge tone="default">{metadata.license}</Badge>}
            </div>
            <p className="mt-1 max-w-2xl text-sm text-[#8b949e]">
              {metadata.description || 'No description provided on GitHub.'}
            </p>
            {metadata.topics.length > 0 && (
              <div className="mt-2 flex flex-wrap gap-1.5">
                {metadata.topics.slice(0, 8).map((t) => (
                  <span
                    key={t}
                    className="rounded-full border border-[#30363d] bg-[#161b22] px-2 py-0.5 text-[11px] text-[#58a6ff]"
                  >
                    {t}
                  </span>
                ))}
              </div>
            )}
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Button
            variant="secondary"
            size="sm"
            onClick={() => analyze(metadata.url, true)}
            disabled={analyzing}
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </Button>
          <a
            href={metadata.url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1.5 rounded-md border border-[#30363d] bg-[#21262d] px-3 py-1.5 text-xs font-medium text-[#c9d1d9] hover:border-[#58a6ff] hover:text-[#e6edf3]"
          >
            View on GitHub
            <ExternalLink className="h-3 w-3" />
          </a>
        </div>
      </div>

      {/* Partial analysis warnings (non-fatal) */}
      {analysis.warnings && analysis.warnings.length > 0 && (
        <div className="rounded-md border border-[#d29922]/40 bg-[#d29922]/10 px-4 py-3 text-xs text-[#e3b341]">
          <div className="flex items-center gap-1.5 font-semibold">
            <AlertCircle className="h-3.5 w-3.5 shrink-0" />
            Partial analysis notes
          </div>
          <ul className="mt-1 list-disc space-y-0.5 pl-5 text-[#e6edf3]/90">
            {analysis.warnings.map((w, i) => (
              <li key={i}>{w}</li>
            ))}
          </ul>
        </div>
      )}

      {/* KPI cards */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Card className="p-4">
          <div className="flex items-center gap-1.5 text-xs text-[#8b949e]">
            <Star className="h-3.5 w-3.5 text-[#e3b341]" /> Stars
          </div>
          <div className="mt-1.5 text-2xl font-semibold text-[#e6edf3]">
            {formatNumber(metadata.stars)}
          </div>
        </Card>
        <Card className="p-4">
          <div className="flex items-center gap-1.5 text-xs text-[#8b949e]">
            <GitFork className="h-3.5 w-3.5 text-[#58a6ff]" /> Forks
          </div>
          <div className="mt-1.5 text-2xl font-semibold text-[#e6edf3]">
            {formatNumber(metadata.forks)}
          </div>
        </Card>
        <Card className="p-4">
          <div className="flex items-center gap-1.5 text-xs text-[#8b949e]">
            <AlertCircle className="h-3.5 w-3.5 text-[#3fb950]" /> Open Issues
          </div>
          <div className="mt-1.5 text-2xl font-semibold text-[#e6edf3]">
            {formatNumber(metadata.open_issues_count)}
          </div>
        </Card>
        <Card className="p-4">
          <div className="flex items-center gap-1.5 text-xs text-[#8b949e]">
            <Calendar className="h-3.5 w-3.5 text-[#8b949e]" /> Last Updated
          </div>
          <div className="mt-2 text-sm font-semibold text-[#e6edf3]">
            {formatDate(metadata.pushed_at || metadata.updated_at)}
          </div>
          <div className="mt-0.5 text-[11px] text-[#6e7681]">
            Branch: <code className="font-mono">{metadata.default_branch}</code>
          </div>
        </Card>
      </div>

      {/* Research Brief + Language Breakdown */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader
            title="Repository Research Brief"
            subtitle={`Pattern: ${architecture.pattern} · Engine: ${analysis.provider}`}
            action={
              <Badge tone="success">
                Blackboard #{blackboard_summary.iteration}
              </Badge>
            }
          />
          <div className="space-y-3 p-4">
            <p className="text-sm leading-relaxed text-[#c9d1d9]">{research_brief}</p>
            <div className="grid grid-cols-2 gap-3 pt-1 sm:grid-cols-4">
              <div className="rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-2">
                <div className="text-[11px] text-[#8b949e]">Files</div>
                <div className="font-mono text-sm font-semibold text-[#e6edf3]">
                  {stats.total_files}
                </div>
              </div>
              <div className="rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-2">
                <div className="text-[11px] text-[#8b949e]">Source files</div>
                <div className="font-mono text-sm font-semibold text-[#e6edf3]">
                  {stats.code_files}
                </div>
              </div>
              <div className="rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-2">
                <div className="text-[11px] text-[#8b949e]">Test files</div>
                <div className="font-mono text-sm font-semibold text-[#e6edf3]">
                  {stats.test_files}
                </div>
              </div>
              <div className="rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-2">
                <div className="text-[11px] text-[#8b949e]">Indexed size</div>
                <div className="font-mono text-sm font-semibold text-[#e6edf3]">
                  {formatBytes(stats.total_bytes)}
                </div>
              </div>
            </div>
            {architecture.frameworks.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5 pt-1">
                <span className="text-xs text-[#8b949e]">Detected stack:</span>
                {architecture.frameworks.map((fw) => (
                  <Badge key={fw} tone="default">
                    {fw}
                  </Badge>
                ))}
              </div>
            )}
          </div>
        </Card>

        <Card>
          <CardHeader
            title={
              <span className="inline-flex items-center gap-1.5">
                <Code2 className="h-4 w-4 text-[#58a6ff]" />
                Languages
              </span>
            }
            subtitle="Byte share from GitHub API"
          />
          <div className="space-y-2.5 p-4">
            {stats.language_breakdown.length === 0 ? (
              <p className="text-xs text-[#8b949e]">No language breakdown available.</p>
            ) : (
              stats.language_breakdown.map((item) => (
                <div key={item.language}>
                  <div className="mb-1 flex items-center justify-between text-xs">
                    <span className="text-[#c9d1d9]">{item.language}</span>
                    <span className="font-mono text-[#8b949e]">{item.percent}%</span>
                  </div>
                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-[#21262d]">
                    <div
                      className="h-full rounded-full bg-[#58a6ff]"
                      style={{ width: `${Math.max(item.percent, 2)}%` }}
                    />
                  </div>
                </div>
              ))
            )}
          </div>
        </Card>
      </div>

      {/* Architecture Visualizer */}
      <Card>
        <CardHeader
          title={
            <span className="inline-flex items-center gap-1.5">
              <Layers className="h-4 w-4 text-[#3fb950]" />
              Architecture Map
            </span>
          }
          subtitle={architecture.summary}
          action={
            <Button variant="secondary" size="sm" onClick={() => navigate('/explorer')}>
              Open File Explorer
            </Button>
          }
        />
        <div className="p-4">
          <ArchitectureGraph architecture={architecture} onSelectFile={handleOpenFile} />
        </div>
      </Card>

      {/* README & Blackboard Recent Records */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader
            title={
              <span className="inline-flex items-center gap-1.5">
                <BookOpen className="h-4 w-4 text-[#8b949e]" />
                README.md
              </span>
            }
            subtitle="Fetched directly from GitHub"
          />
          <div className="max-h-[560px] overflow-y-auto p-5">
            {readme ? (
              <div className="rm-prose">
                <ReactMarkdown
                  remarkPlugins={[remarkGfm]}
                  components={{
                    a: ({ href, children, ...props }) => {
                      let resolved = href || '';
                      if (
                        resolved &&
                        !resolved.startsWith('#') &&
                        !/^(https?:|mailto:)/i.test(resolved)
                      ) {
                        const clean = resolved.replace(/^\.\//, '').replace(/^\//, '');
                        resolved = `https://github.com/${metadata.full_name}/blob/${metadata.default_branch}/${clean}`;
                      }
                      return (
                        <a
                          {...props}
                          href={resolved}
                          target={resolved.startsWith('#') ? undefined : '_blank'}
                          rel={resolved.startsWith('#') ? undefined : 'noreferrer'}
                        >
                          {children}
                        </a>
                      );
                    },
                    img: ({ src, alt, ...props }) => {
                      let resolved = src || '';
                      if (resolved && !/^(https?:|data:)/i.test(resolved)) {
                        const clean = resolved.replace(/^\.\//, '').replace(/^\//, '');
                        resolved = `https://raw.githubusercontent.com/${metadata.full_name}/${metadata.default_branch}/${clean}`;
                      }
                      return <img {...props} src={resolved} alt={alt || ''} />;
                    },
                  }}
                >
                  {readme}
                </ReactMarkdown>
              </div>
            ) : (
              <p className="text-sm text-[#8b949e]">No README file found in this repository.</p>
            )}
          </div>
        </Card>

        <Card>
          <CardHeader
            title="Swarm Blackboard Log"
            subtitle={`${blackboard_summary.cached_files_count} cached files · ${blackboard_summary.record_count} records`}
          />
          <div className="max-h-[560px] space-y-2.5 overflow-y-auto p-4">
            {blackboard_summary.recent_records.length === 0 ? (
              <p className="text-xs text-[#8b949e]">No agent records yet.</p>
            ) : (
              [...blackboard_summary.recent_records].reverse().map((rec) => (
                <div
                  key={rec.id}
                  className="rounded-md border border-[#30363d] bg-[#0d1117] p-3 text-xs"
                >
                  <div className="flex flex-wrap items-center justify-between gap-1.5">
                    <span className="font-mono text-[11px] text-[#3fb950]">{rec.agent}</span>
                    <VerificationBadge status={rec.verification_status} />
                  </div>
                  <p className="mt-1.5 leading-relaxed text-[#c9d1d9]">{rec.summary}</p>
                  {rec.source_file && (
                    <button
                      type="button"
                      onClick={() => handleOpenFile(rec.source_file!)}
                      className="mt-1.5 font-mono text-[11px] text-[#58a6ff] hover:underline"
                    >
                      {rec.source_file}
                    </button>
                  )}
                </div>
              ))
            )}
          </div>
        </Card>
      </div>
    </div>
  );
}
