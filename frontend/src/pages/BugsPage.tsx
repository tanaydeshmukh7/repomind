import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Bug, CheckSquare, Loader2, RefreshCw, Square } from 'lucide-react';
import { useRepo } from '../hooks/useRepoContext';
import { api } from '../services/api';
import type { SeverityLevel } from '../types';
import {
  Badge,
  Button,
  Card,
  CardHeader,
  EmptyState,
  ErrorBanner,
  SeverityBadge,
  VerificationBadge,
} from '../components/ui';

const CODE_EXTS = new Set([
  '.py', '.ts', '.tsx', '.js', '.jsx', '.mjs', '.cjs',
  '.go', '.rs', '.java', '.kt', '.rb', '.php', '.cs', '.cpp', '.c',
]);

export function BugsPage() {
  const { analysis, repoUrl, selectedFile, bugReport, setBugReport, setSelectedFile } = useRepo();
  const navigate = useNavigate();
  const [picked, setPicked] = useState<string[]>(() => (selectedFile ? [selectedFile] : []));
  const [filterText, setFilterText] = useState('');
  const [severityFilter, setSeverityFilter] = useState<'all' | SeverityLevel>('all');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setPicked(selectedFile ? [selectedFile] : []);
  }, [analysis?.metadata.repo_key]); // eslint-disable-line react-hooks/exhaustive-deps

  const sourceFiles = useMemo(() => {
    if (!analysis) return [];
    const list = analysis.tree
      .filter((n) => n.type === 'blob' && n.extension && CODE_EXTS.has(n.extension.toLowerCase()))
      .map((n) => n.path);
    const q = filterText.trim().toLowerCase();
    return q ? list.filter((p) => p.toLowerCase().includes(q)).slice(0, 80) : list.slice(0, 80);
  }, [analysis, filterText]);

  const toggleFile = (path: string) => {
    setPicked((prev) => {
      if (prev.includes(path)) return prev.filter((p) => p !== path);
      if (prev.length >= 8) return prev;
      return [...prev, path];
    });
  };

  const runScan = async (forceRefresh = false) => {
    if (!analysis || picked.length === 0) {
      setError('Select at least one source file (up to 8) to scan.');
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const res = await api.scanBugs(repoUrl || analysis.metadata.url, picked, forceRefresh);
      setBugReport(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Bug scan failed.');
    } finally {
      setLoading(false);
    }
  };

  if (!analysis) {
    return (
      <EmptyState
        icon={<Bug className="h-5 w-5" />}
        title="Analyze a repository first"
        description="Load a public GitHub repository to run AST checks, security pattern scans, and optional AI code review."
        action={
          <Button variant="primary" onClick={() => navigate('/dashboard')}>
            Go to Overview
          </Button>
        }
      />
    );
  }

  const visibleFindings = (bugReport?.findings || []).filter(
    (f) => severityFilter === 'all' || f.severity === severityFilter
  );

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-[#e6edf3]">Bug Detection Report</h1>
          <p className="text-xs text-[#8b949e]">
            Distinguishes deterministic <code className="font-mono text-[#3fb950]">verified_static</code> checks from AI/heuristic suggestions.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            variant="primary"
            onClick={() => runScan(false)}
            disabled={loading || picked.length === 0}
          >
            {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Bug className="h-3.5 w-3.5" />}
            Scan {picked.length > 0 ? `(${picked.length})` : ''}
          </Button>
          {bugReport && (
            <Button
              variant="secondary"
              onClick={() => runScan(true)}
              disabled={loading || picked.length === 0}
              title="Force re-scan bypassing blackboard cache"
            >
              <RefreshCw className="h-3.5 w-3.5" />
            </Button>
          )}
        </div>
      </div>

      {/* File picker */}
      <Card>
        <CardHeader
          title={`Select source files (${picked.length}/8)`}
          subtitle="Click up to 8 source files to inspect with BugDetectionAgent"
          action={
            <input
              type="text"
              value={filterText}
              onChange={(e) => setFilterText(e.target.value)}
              placeholder="Filter source files…"
              className="rounded-md border border-[#30363d] bg-[#0d1117] px-2.5 py-1 text-xs text-[#e6edf3] placeholder-[#6e7681] focus:border-[#58a6ff] focus:outline-none"
            />
          }
        />
        <div className="max-h-56 overflow-y-auto p-3">
          {sourceFiles.length === 0 ? (
            <p className="text-xs text-[#8b949e]">No matching source files found.</p>
          ) : (
            <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2 lg:grid-cols-3">
              {sourceFiles.map((fp) => {
                const active = picked.includes(fp);
                return (
                  <button
                    key={fp}
                    type="button"
                    onClick={() => toggleFile(fp)}
                    className={`flex items-center gap-2 rounded-md border px-2.5 py-1.5 text-left font-mono text-xs transition-colors ${
                      active
                        ? 'border-[#58a6ff] bg-[#58a6ff]/10 text-[#e6edf3]'
                        : 'border-[#30363d] bg-[#0d1117] text-[#c9d1d9] hover:border-[#484f58]'
                    }`}
                  >
                    {active ? (
                      <CheckSquare className="h-3.5 w-3.5 shrink-0 text-[#58a6ff]" />
                    ) : (
                      <Square className="h-3.5 w-3.5 shrink-0 text-[#6e7681]" />
                    )}
                    <span className="truncate">{fp}</span>
                  </button>
                );
              })}
            </div>
          )}
        </div>
      </Card>

      {error && <ErrorBanner message={error} onDismiss={() => setError(null)} />}

      {bugReport && (
        <>
          {/* Summary KPI strip */}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-6">
            {(['high', 'medium', 'low', 'info'] as const).map((sev) => (
              <Card key={sev} className="p-3">
                <div className="text-[11px] uppercase tracking-wider text-[#8b949e]">{sev}</div>
                <div className="mt-1 text-xl font-semibold text-[#e6edf3]">
                  {bugReport.summary[sev] || 0}
                </div>
              </Card>
            ))}
            <Card className="p-3">
              <div className="text-[11px] text-[#3fb950]">Verified static</div>
              <div className="mt-1 text-xl font-semibold text-[#e6edf3]">
                {bugReport.summary.verified_static || 0}
              </div>
            </Card>
            <Card className="p-3">
              <div className="text-[11px] text-[#58a6ff]">AI / heuristic</div>
              <div className="mt-1 text-xl font-semibold text-[#e6edf3]">
                {bugReport.summary.ai_or_heuristic || 0}
              </div>
            </Card>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-[#30363d] bg-[#161b22] px-3.5 py-2.5 text-xs text-[#8b949e]">
            <span>{bugReport.note}</span>
            <div className="flex flex-wrap items-center gap-1.5">
              {bugReport.skipped_cached_files.length > 0 && (
                <Badge tone="success">
                  {bugReport.skipped_cached_files.length} cached
                </Badge>
              )}
              <Badge tone="default">Blackboard #{bugReport.blackboard_iteration}</Badge>
            </div>
          </div>

          {/* Severity filter */}
          <div className="flex flex-wrap items-center gap-1.5">
            {(['all', 'high', 'medium', 'low', 'info'] as const).map((sev) => (
              <button
                key={sev}
                type="button"
                onClick={() => setSeverityFilter(sev)}
                className={`rounded-md border px-2.5 py-1 text-xs font-medium capitalize ${
                  severityFilter === sev
                    ? 'border-[#58a6ff] bg-[#58a6ff]/15 text-[#58a6ff]'
                    : 'border-[#30363d] bg-[#161b22] text-[#8b949e] hover:text-[#e6edf3]'
                }`}
              >
                {sev}
              </button>
            ))}
          </div>

          {visibleFindings.length === 0 ? (
            <EmptyState
              icon={<Bug className="h-5 w-5" />}
              title="No matching findings"
              description="No issues matched the active filter across the scanned files."
            />
          ) : (
            <div className="space-y-3">
              {visibleFindings.map((f) => (
                <Card key={f.id} className="p-4">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <SeverityBadge severity={f.severity} />
                      <VerificationBadge status={f.verification_status} />
                      <Badge tone="default">{f.category}</Badge>
                    </div>
                    <button
                      type="button"
                      onClick={() => {
                        setSelectedFile(f.file_path);
                        navigate('/explorer');
                      }}
                      className="font-mono text-xs text-[#58a6ff] hover:underline"
                    >
                      {f.file_path}:{f.line_start}
                      {f.line_end && f.line_end !== f.line_start ? `-${f.line_end}` : ''}
                    </button>
                  </div>
                  <h3 className="mt-2.5 text-sm font-semibold text-[#e6edf3]">{f.title}</h3>
                  {f.snippet && (
                    <pre className="mt-2 overflow-x-auto rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-2 font-mono text-xs text-[#c9d1d9]">
                      <code>{f.snippet}</code>
                    </pre>
                  )}
                  <p className="mt-2 text-xs leading-relaxed text-[#c9d1d9]">{f.explanation}</p>
                  <div className="mt-2 rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-2 text-xs">
                    <span className="font-semibold text-[#3fb950]">Suggested fix: </span>
                    <span className="text-[#c9d1d9]">{f.suggestion}</span>
                  </div>
                </Card>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}
