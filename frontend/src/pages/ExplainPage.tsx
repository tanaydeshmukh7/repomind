import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { CheckCircle2, Loader2, RefreshCw, Sparkles } from 'lucide-react';
import { useRepo } from '../hooks/useRepoContext';
import { api } from '../services/api';
import type { ExplainResponse, ExplanationLevel } from '../types';
import {
  Badge,
  Button,
  Card,
  CardHeader,
  EmptyState,
  ErrorBanner,
  VerificationBadge,
} from '../components/ui';

export function ExplainPage() {
  const { analysis, repoUrl, selectedFile, setSelectedFile } = useRepo();
  const navigate = useNavigate();
  const [filePath, setFilePath] = useState(selectedFile || '');
  const [symbol, setSymbol] = useState('');
  const [level, setLevel] = useState<ExplanationLevel>('beginner');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ExplainResponse | null>(null);

  useEffect(() => {
    if (selectedFile) setFilePath(selectedFile);
  }, [selectedFile]);

  const fileOptions = useMemo(() => {
    if (!analysis) return [];
    return analysis.tree
      .filter((n) => n.type === 'blob')
      .map((n) => n.path)
      .slice(0, 400);
  }, [analysis]);

  const runExplain = async (forceRefresh = false) => {
    if (!analysis || !filePath.trim()) {
      setError('Select a repository file to explain.');
      return;
    }
    setLoading(true);
    setError(null);
    setSelectedFile(filePath.trim());
    try {
      const data = await api.explainCode({
        repo_url: repoUrl || analysis.metadata.url,
        file_path: filePath.trim(),
        symbol: symbol.trim() || null,
        level,
        force_refresh: forceRefresh,
      });
      setResult(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to explain file.');
    } finally {
      setLoading(false);
    }
  };

  if (!analysis) {
    return (
      <EmptyState
        icon={<Sparkles className="h-5 w-5" />}
        title="Analyze a repository first"
        description="Load a GitHub repository so RepoMind's CodeAnalysisAgent can inspect files, imports, symbols, and execution flow."
        action={
          <Button variant="primary" onClick={() => navigate('/dashboard')}>
            Go to Overview
          </Button>
        }
      />
    );
  }

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-lg font-semibold text-[#e6edf3]">AI Code Explainer</h1>
        <p className="text-xs text-[#8b949e]">
          Powered by <code className="font-mono text-[#3fb950]">CodeAnalysisAgent</code> with SHA-based blackboard caching so unchanged files are reused instantaneously.
        </p>
      </div>

      <Card className="p-4">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-12">
          <div className="md:col-span-6">
            <label className="mb-1 block text-xs font-medium text-[#8b949e]">File path</label>
            <input
              list="repomind-files"
              value={filePath}
              onChange={(e) => setFilePath(e.target.value)}
              placeholder="e.g. src/main.py"
              className="w-full rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-2 font-mono text-xs text-[#e6edf3] focus:border-[#58a6ff] focus:outline-none"
            />
            <datalist id="repomind-files">
              {fileOptions.map((p) => (
                <option key={p} value={p} />
              ))}
            </datalist>
          </div>
          <div className="md:col-span-6">
            <label className="mb-1 block text-xs font-medium text-[#8b949e]">
              Function / symbol (optional)
            </label>
            <input
              type="text"
              value={symbol}
              onChange={(e) => setSymbol(e.target.value)}
              placeholder="Entire file"
              className="w-full rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-2 font-mono text-xs text-[#e6edf3] focus:border-[#58a6ff] focus:outline-none"
            />
          </div>
        </div>
        <div className="mt-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <span className="text-xs font-medium text-[#8b949e]">Depth:</span>
            <div className="inline-flex rounded-md border border-[#30363d] bg-[#0d1117] p-0.5">
              {(['beginner', 'advanced'] as const).map((lvl) => (
                <button
                  key={lvl}
                  type="button"
                  onClick={() => setLevel(lvl)}
                  className={`rounded px-3 py-1 text-xs font-medium capitalize whitespace-nowrap transition-colors ${
                    level === lvl
                      ? 'bg-[#21262d] text-[#e6edf3]'
                      : 'text-[#8b949e] hover:text-[#e6edf3]'
                  }`}
                >
                  {lvl}
                </button>
              ))}
            </div>
          </div>
          <div className="flex items-center gap-2">
            <Button
              variant="primary"
              onClick={() => runExplain(false)}
              disabled={loading}
            >
              {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
              Explain Code
            </Button>
            {result && (
              <Button
                variant="secondary"
                size="md"
                onClick={() => runExplain(true)}
                disabled={loading}
                title="Bypass blackboard cache"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                Re-run
              </Button>
            )}
          </div>
        </div>
      </Card>

      {error && <ErrorBanner message={error} onDismiss={() => setError(null)} />}

      {!result && !loading && (
        <EmptyState
          icon={<Sparkles className="h-5 w-5" />}
          title="Select a file and click Explain"
          description="RepoMind extracts imports, symbols, and execution flow, then writes the result to the persistent Swarm Blackboard."
        />
      )}

      {result && (
        <div className="space-y-4">
          <Card>
            <CardHeader
              title={
                <span className="font-mono text-sm">
                  {result.file_path}
                  {result.symbol ? ` :: ${result.symbol}` : ''}
                </span>
              }
              subtitle={`Audience: ${result.level} · Provider: ${result.provider} · Blackboard #${result.blackboard_iteration}`}
              action={
                <div className="flex flex-wrap items-center gap-1.5">
                  {result.cached && (
                    <Badge tone="success">
                      <CheckCircle2 className="h-3 w-3" />
                      Reused from blackboard cache
                    </Badge>
                  )}
                  <VerificationBadge status={result.verification_status} />
                </div>
              }
            />
            <div className="space-y-4 p-4">
              <div>
                <h4 className="text-xs font-semibold uppercase tracking-wider text-[#8b949e]">
                  Purpose
                </h4>
                <p className="mt-1 text-sm leading-relaxed text-[#e6edf3]">{result.purpose}</p>
              </div>
              <div>
                <h4 className="text-xs font-semibold uppercase tracking-wider text-[#8b949e]">
                  Explanation
                </h4>
                <p className="mt-1 text-sm leading-relaxed text-[#c9d1d9]">{result.summary}</p>
              </div>
            </div>
          </Card>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <Card>
              <CardHeader title="Execution Flow" subtitle="Step-by-step control outline" />
              <ol className="space-y-2 p-4 text-xs text-[#c9d1d9]">
                {result.execution_flow.map((step, i) => (
                  <li key={i} className="flex items-start gap-2.5">
                    <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-[#30363d] bg-[#0d1117] font-mono text-[10px] text-[#58a6ff]">
                      {i + 1}
                    </span>
                    <span className="pt-0.5 leading-relaxed">{step}</span>
                  </li>
                ))}
              </ol>
            </Card>

            <Card>
              <CardHeader
                title="Dependencies"
                subtitle={`${result.dependencies.length} static import(s) detected`}
              />
              <div className="p-4">
                {result.dependencies.length === 0 ? (
                  <p className="text-xs text-[#8b949e]">No external or local imports detected.</p>
                ) : (
                  <div className="flex flex-wrap gap-1.5">
                    {result.dependencies.map((dep) => (
                      <Badge key={dep} tone="default" className="font-mono">
                        {dep}
                      </Badge>
                    ))}
                  </div>
                )}
              </div>
            </Card>
          </div>

          {result.key_symbols.length > 0 && (
            <Card>
              <CardHeader
                title="Detected Symbols"
                subtitle="Click a symbol to focus explanation on it"
              />
              <div className="divide-y divide-[#21262d]">
                {result.key_symbols.map((sym) => (
                  <div
                    key={`${sym.kind}-${sym.name}-${sym.line}`}
                    className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-xs"
                  >
                    <div className="flex items-center gap-2">
                      <Badge tone="accent">{sym.kind}</Badge>
                      <button
                        type="button"
                        onClick={() => setSymbol(sym.name)}
                        className="font-mono font-medium text-[#e6edf3] hover:text-[#58a6ff]"
                      >
                        {sym.name}
                      </button>
                      {sym.detail && <span className="text-[#8b949e]">— {sym.detail}</span>}
                    </div>
                    <span className="font-mono text-[#6e7681]">Line {sym.line}</span>
                  </div>
                ))}
              </div>
            </Card>
          )}

          {result.tips.length > 0 && (
            <Card className="p-4">
              <h4 className="text-xs font-semibold uppercase tracking-wider text-[#8b949e]">
                Reading Notes &amp; Tips
              </h4>
              <ul className="mt-2 list-disc space-y-1 pl-5 text-xs text-[#c9d1d9]">
                {result.tips.map((tip, i) => (
                  <li key={i}>{tip}</li>
                ))}
              </ul>
            </Card>
          )}
        </div>
      )}
    </div>
  );
}
