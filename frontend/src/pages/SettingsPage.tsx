import React, { useEffect, useState } from 'react';
import {
  CheckCircle2,
  Database,
  ExternalLink,
  GitCompare,
  Info,
  Layers,
  Loader2,
  RefreshCw,
  ShieldCheck,
  TriangleAlert,
} from 'lucide-react';
import { useRepo } from '../hooks/useRepoContext';
import { api } from '../services/api';
import type { BlackboardStatusResponse, CompareResponse, IrysConnectionState } from '../types';
import {
  Badge,
  Button,
  Card,
  CardHeader,
  ErrorBanner,
  LoadingBlock,
} from '../components/ui';
import { BlackboardStatusPanel } from '../components/BlackboardStatusPanel';

function irysStateTone(state?: IrysConnectionState): 'default' | 'accent' | 'success' | 'warning' | 'danger' {
  switch (state) {
    case 'connected':
      return 'success';
    case 'configured':
      return 'accent';
    case 'awaiting_access':
      return 'warning';
    case 'connection_failed':
      return 'danger';
    default:
      return 'default';
  }
}

export function SettingsPage() {
  const { integrations, refreshIntegrations, analysis, repoUrl, selectedFile } = useRepo();
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [swarmState, setSwarmState] = useState<Record<string, unknown> | null>(null);
  const [supabaseStatus, setSupabaseStatus] = useState<BlackboardStatusResponse['supabase'] | null>(null);

  // Provider comparison state
  const [compareQuestion, setCompareQuestion] = useState(
    'How is this repository structured and which files should a new contributor read first?'
  );
  const [comparing, setComparing] = useState(false);
  const [compareError, setCompareError] = useState<string | null>(null);
  const [compareResult, setCompareResult] = useState<CompareResponse | null>(null);

  const handleRefresh = async () => {
    setRefreshing(true);
    setError(null);
    try {
      await Promise.all([
        refreshIntegrations(),
        api.getSupabaseStatus().then(setSupabaseStatus).catch(() => {}),
      ]);
      if (analysis) {
        const st = await api.getSwarmState(repoUrl || analysis.metadata.url);
        setSwarmState(st);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not reach backend API.');
    } finally {
      setRefreshing(false);
    }
  };

  const handleCompare = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!analysis || !compareQuestion.trim()) return;
    setComparing(true);
    setCompareError(null);
    try {
      const res = await api.compareProviders({
        repo_url: repoUrl || analysis.metadata.url,
        question: compareQuestion.trim(),
        focus_files: selectedFile ? [selectedFile] : [],
      });
      setCompareResult(res);
    } catch (err) {
      setCompareError(err instanceof Error ? err.message : 'Provider comparison failed.');
    } finally {
      setComparing(false);
    }
  };

  useEffect(() => {
    api.getSupabaseStatus().then(setSupabaseStatus).catch(() => {});
  }, []);

  useEffect(() => {
    if (analysis) {
      api
        .getSwarmState(repoUrl || analysis.metadata.url)
        .then((res) => setSwarmState(res))
        .catch(() => {});
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [analysis?.metadata.repo_key]);

  if (!integrations && refreshing) {
    return <LoadingBlock label="Checking backend integration status…" />;
  }

  const irysDetails = integrations?.irys_details;
  const irysState = integrations?.irys_connection_state || 'not_configured';
  const irysLabel = integrations?.irys_connection_state_label || 'Not configured';
  const hostedIrysOptional = irysState === 'not_configured' && irysDetails?.hosted_irys_optional !== false;
  const activeAiRoute = irysDetails?.active_ai_route || (integrations?.provider_mode === 'live_llm' ? integrations.provider_label : null);

  const supabaseVerifiedRW = supabaseStatus?.status === 'connected_read_write_verified';
  const supabaseVerifiedR = supabaseStatus?.status === 'connected_read_verified';
  const persistentTitle = supabaseVerifiedRW
    ? 'Supabase Connected'
    : supabaseVerifiedR
      ? 'Supabase Read Verified'
      : integrations?.supabase_configured
        ? supabaseStatus?.status === 'schema_missing'
          ? 'Supabase Schema Missing'
          : 'Supabase Configured'
        : 'Disk JSON Blackboard Active';
  const persistentSubtitle = supabaseVerifiedRW
    ? 'Cloud sync active and verified across all 3 tables.'
    : supabaseVerifiedR
      ? 'All 3 tables readable; write verification pending or restricted.'
      : integrations?.supabase_configured && supabaseStatus?.status !== 'schema_missing'
        ? 'Credentials detected — verify live read/write access in the Supabase card below.'
        : null;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-[#e6edf3]">Settings &amp; Integrations</h1>
          <p className="text-xs text-[#8b949e]">
            Secrets remain strictly server-side in <code className="font-mono text-[#c9d1d9]">backend/.env</code> — never exposed to the browser.
          </p>
        </div>
        <Button variant="secondary" size="sm" onClick={handleRefresh} disabled={refreshing}>
          <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? 'animate-spin' : ''}`} />
          Refresh Status
        </Button>
      </div>

      {error && <ErrorBanner message={error} onDismiss={() => setError(null)} />}

      {/* Live status cards */}
      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <Card className="p-4">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-[#8b949e]">GitHub REST API</span>
            <Badge tone={integrations?.github_token_configured ? 'success' : 'warning'}>
              {integrations?.github_token_configured ? 'Authenticated' : 'Public mode'}
            </Badge>
          </div>
          <p className="mt-2 text-sm font-semibold text-[#e6edf3]">
            {integrations?.github_rate_limit_hint || 'Checking…'}
          </p>
          <p className="mt-1 text-xs text-[#8b949e]">
            Set <code className="font-mono">GITHUB_TOKEN</code> in backend env for 5,000 req/hr.
          </p>
        </Card>

        <Card className="p-4">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-[#8b949e]">AI Provider Adapter</span>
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
          <p className="mt-2 text-sm font-semibold text-[#e6edf3]">
            {integrations?.provider_label || 'Local Static & Heuristic Engine'}
          </p>
          <p className="mt-1 text-xs text-[#8b949e]">
            Switch via <code className="font-mono">AI_PROVIDER</code> in <code className="font-mono">backend/.env</code>.
          </p>
        </Card>

        <Card className="p-4">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-[#8b949e]">Persistent State</span>
            <Badge tone={supabaseVerifiedRW ? 'success' : 'accent'}>
              <Database className="h-3 w-3" />
              {integrations?.state_backend === 'supabase' ? 'Supabase' : 'Local Blackboard'}
            </Badge>
          </div>
          <p className="mt-2 text-sm font-semibold text-[#e6edf3]">{persistentTitle}</p>
          <p className="mt-1 text-xs text-[#8b949e]">
            {persistentSubtitle ? (
              persistentSubtitle
            ) : (
              <>
                Run <code className="font-mono">backend/supabase_schema.sql</code> to enable cloud sync.
              </>
            )}
          </p>
        </Card>
      </div>

      {/* Dedicated Irys Integration Information Panel */}
      <BlackboardStatusPanel />

      <Card>
        <CardHeader
          title={
            <span className="inline-flex items-center gap-2">
              <Layers className="h-4 w-4 text-[#58a6ff]" />
              Irys AI &amp; Stateful Swarms Integration Panel
            </span>
          }
          subtitle={
            activeAiRoute
              ? `Active AI route: ${activeAiRoute} · Hosted Irys AI is optional and non-blocking`
              : 'Backend-only configuration · Hosted Irys AI is optional until official endpoints are verified'
          }
          action={
            <Badge tone={hostedIrysOptional ? (activeAiRoute ? 'accent' : 'default') : irysStateTone(irysState)}>
              {irysState === 'connected' ? (
                <CheckCircle2 className="h-3 w-3" />
              ) : hostedIrysOptional ? (
                <Info className="h-3 w-3" />
              ) : (
                <TriangleAlert className="h-3 w-3" />
              )}
              {hostedIrysOptional
                ? activeAiRoute
                  ? `Hosted API optional · Using ${activeAiRoute}`
                  : 'Optional · Not configured'
                : irysLabel}
            </Badge>
          }
        />
        <div className="space-y-4 p-4 text-xs leading-relaxed text-[#c9d1d9]">
          <p>{integrations?.irys_note}</p>

          {/* Backend env checklist (boolean flags only, zero secrets ever returned) */}
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
            <div className="flex items-center justify-between rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-2">
              <code className="font-mono text-[11px] text-[#c9d1d9]">IRYS_API_KEY</code>
              <Badge tone={irysDetails?.api_key_set ? 'accent' : 'default'}>
                {irysDetails?.api_key_set ? 'Set' : 'Not set'}
              </Badge>
            </div>
            <div className="flex items-center justify-between rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-2">
              <code className="font-mono text-[11px] text-[#c9d1d9]">IRYS_API_BASE_URL</code>
              <Badge tone={irysDetails?.base_url_set ? (irysDetails.base_url_valid ? 'accent' : 'danger') : 'default'}>
                {irysDetails?.base_url_set
                  ? irysDetails.base_url_valid
                    ? 'Valid URL'
                    : 'Invalid'
                  : 'Not set'}
              </Badge>
            </div>
            <div className="flex items-center justify-between rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-2">
              <code className="font-mono text-[11px] text-[#c9d1d9]">IRYS_MODEL</code>
              <Badge tone={irysDetails?.model_configured ? 'accent' : 'default'}>
                {irysDetails?.model_configured ? irysDetails.model_name : 'Unset'}
              </Badge>
            </div>
          </div>

          {/* Connection states legend */}
          <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
            <span className="mr-1 text-[#8b949e]">Hosted Irys AI state:</span>
            {(
              [
                ['not_configured', 'Not configured (optional)'],
                ['awaiting_access', 'Awaiting access'],
                ['configured', 'Configured'],
                ['connected', 'Connected'],
                ['connection_failed', 'Connection failed'],
              ] as [IrysConnectionState, string][]
            ).map(([key, label]) => (
              <Badge
                key={key}
                tone={key === irysState ? irysStateTone(key) : 'default'}
                className={key === irysState ? 'ring-1 ring-[#58a6ff]/40' : 'opacity-60'}
              >
                {label}
              </Badge>
            ))}
          </div>

          {/* Prepared RepoMind Irys Use Cases */}
          {irysDetails?.use_cases && irysDetails.use_cases.length > 0 && (
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
              {irysDetails.use_cases.map((uc) => {
                const isActive =
                  uc.status === 'active_local_blackboard' ||
                  uc.routing_status === 'active_provider' ||
                  uc.routing_status === 'active_swarms_gemini';
                const badgeTone = isActive
                  ? 'success'
                  : uc.routing_status === 'pending_api'
                    ? 'warning'
                    : 'default';
                const badgeLabel =
                  uc.routing_label ||
                  (uc.status === 'active_local_blackboard'
                    ? 'Active (local blackboard)'
                    : hostedIrysOptional
                      ? 'Local engine · Hosted API optional'
                      : 'Interface ready · Pending API');
                return (
                  <div
                    key={uc.id}
                    className="rounded-md border border-[#30363d] bg-[#0d1117] p-3"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <span className="font-semibold text-[#e6edf3]">{uc.title}</span>
                    </div>
                    <p className="mt-1 text-[11px] text-[#8b949e]">{uc.description}</p>
                    <div className="mt-2 flex flex-wrap items-center gap-1.5">
                      <Badge tone={badgeTone}>{badgeLabel}</Badge>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="rounded-md border border-[#30363d] bg-[#0d1117] p-3">
              <div className="flex items-center gap-1.5 font-semibold text-[#3fb950]">
                <CheckCircle2 className="h-3.5 w-3.5" />
                Implemented &amp; Active
              </div>
              <ul className="mt-1.5 list-disc space-y-1 pl-4 text-[#8b949e]">
                <li>Dedicated backend adapter (`app/irys_adapter.py`) with secret scrubbing</li>
                <li>5-agent typed blackboard orchestration &amp; SHA-keyed caching</li>
                <li>5 use-case integration interfaces prepared without fake endpoints</li>
                <li>Provider comparison endpoint (`POST /api/compare`)</li>
              </ul>
            </div>
            <div className="rounded-md border border-[#30363d] bg-[#0d1117] p-3">
              <div className="flex items-center gap-1.5 font-semibold text-[#8b949e]">
                <ShieldCheck className="h-3.5 w-3.5" />
                Optional · Hosted Irys AI Requirements
              </div>
              <ul className="mt-1.5 list-disc space-y-1 pl-4 text-[#8b949e]">
                {(irysDetails?.pending_requirements || [
                  'Approved developer credentials (IRYS_API_KEY) from Irys API portal',
                  'Verified official API base URL & endpoint schema',
                ]).map((req) => (
                  <li key={req}>{req}</li>
                ))}
              </ul>
              <div className="mt-2.5 flex flex-wrap gap-3">
                <a
                  href="https://www.irys.ai/irys-api"
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 text-[#58a6ff] hover:underline"
                >
                  Irys API Portal <ExternalLink className="h-3 w-3" />
                </a>
                <a
                  href="https://github.com/dl1683/irys-stateful-swarms"
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 text-[#58a6ff] hover:underline"
                >
                  irys-stateful-swarms <ExternalLink className="h-3 w-3" />
                </a>
              </div>
            </div>
          </div>
        </div>
      </Card>

      {/* Provider Comparison Workflow */}
      <Card>
        <CardHeader
          title={
            <span className="inline-flex items-center gap-2">
              <GitCompare className="h-4 w-4 text-[#58a6ff]" />
              Provider Comparison (Local vs Irys)
            </span>
          }
          subtitle="Run the same repository question through both adapters to compare latency, grounding, and metrics"
        />
        <div className="space-y-4 p-4">
          {!analysis ? (
            <p className="text-xs text-[#8b949e]">
              Analyze a GitHub repository first to run a live side-by-side comparison.
            </p>
          ) : (
            <form onSubmit={handleCompare} className="flex flex-col gap-2 sm:flex-row">
              <input
                type="text"
                value={compareQuestion}
                onChange={(e) => setCompareQuestion(e.target.value)}
                placeholder="Ask a question about the analyzed repository…"
                className="flex-1 rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-2 text-xs text-[#e6edf3] placeholder-[#6e7681] focus:border-[#58a6ff] focus:outline-none"
              />
              <Button type="submit" variant="primary" size="sm" disabled={comparing || !compareQuestion.trim()}>
                {comparing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <GitCompare className="h-3.5 w-3.5" />}
                Compare
              </Button>
            </form>
          )}

          {compareError && <ErrorBanner message={compareError} onDismiss={() => setCompareError(null)} />}

          {compareResult && (
            <div className="space-y-3">
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                {[compareResult.local_result, compareResult.irys_result].map((entry) => (
                  <div
                    key={entry.provider}
                    className="rounded-md border border-[#30363d] bg-[#0d1117] p-3.5 text-xs"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-[#e6edf3]">{entry.label}</span>
                      <Badge
                        tone={
                          entry.status === 'completed'
                            ? 'success'
                            : entry.status === 'pending'
                              ? 'warning'
                              : 'danger'
                        }
                      >
                        {entry.status}
                      </Badge>
                    </div>
                    <div className="mt-2.5 grid grid-cols-2 gap-2 text-[11px]">
                      <div className="rounded border border-[#21262d] bg-[#161b22] px-2 py-1.5">
                        <div className="text-[#6e7681]">Latency</div>
                        <div className="font-mono text-[#e6edf3]">{entry.latency_ms} ms</div>
                      </div>
                      <div className="rounded border border-[#21262d] bg-[#161b22] px-2 py-1.5">
                        <div className="text-[#6e7681]">Source accuracy</div>
                        <div className="font-mono text-[#e6edf3]">
                          {entry.source_accuracy !== null
                            ? `${Math.round(entry.source_accuracy * 100)}%`
                            : 'N/A'}
                        </div>
                      </div>
                      <div className="rounded border border-[#21262d] bg-[#161b22] px-2 py-1.5">
                        <div className="text-[#6e7681]">Quality (heuristic)</div>
                        <div className="font-mono text-[#e6edf3]">
                          {entry.response_quality_heuristic !== null
                            ? `${entry.response_quality_heuristic.toFixed(2)} / 1.00`
                            : 'N/A'}
                        </div>
                      </div>
                      <div className="rounded border border-[#21262d] bg-[#161b22] px-2 py-1.5">
                        <div className="text-[#6e7681]">Token usage</div>
                        <div className="font-mono text-[#e6edf3]">
                          {entry.token_usage.exposed_by_provider && entry.token_usage.total_tokens !== null
                            ? `${entry.token_usage.total_tokens} tok`
                            : 'Not exposed'}
                        </div>
                      </div>
                    </div>
                    {entry.response ? (
                      <pre className="mt-2.5 max-h-40 overflow-auto whitespace-pre-wrap rounded border border-[#21262d] bg-[#161b22] p-2 font-sans text-[11px] leading-relaxed text-[#c9d1d9]">
                        {entry.response}
                      </pre>
                    ) : (
                      <p className="mt-2.5 rounded border border-[#21262d] bg-[#161b22] p-2 text-[11px] text-[#8b949e]">
                        {entry.note || 'No output returned.'}
                      </p>
                    )}
                  </div>
                ))}
              </div>
              <p className="text-[11px] text-[#6e7681]">{compareResult.metrics_note}</p>
            </div>
          )}
        </div>
      </Card>

      {/* Interchangeable AI providers */}
      <Card>
        <CardHeader
          title="Interchangeable AI Providers"
          subtitle="Select any adapter in backend/.env via AI_PROVIDER"
        />
        <div className="divide-y divide-[#21262d]">
          {(integrations?.available_providers || []).map((p) => (
            <div
              key={p.id}
              className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-xs"
            >
              <div>
                <div className="flex items-center gap-2">
                  <span className="font-semibold text-[#e6edf3]">{p.label}</span>
                  <code className="rounded bg-[#0d1117] px-1.5 py-0.5 font-mono text-[11px] text-[#8b949e]">
                    AI_PROVIDER={p.id}
                  </code>
                </div>
                <p className="mt-0.5 text-[#8b949e]">{p.description}</p>
              </div>
              <Badge
                tone={
                  p.status === 'ready' || p.status === 'connected'
                    ? 'success'
                    : p.status === 'configured'
                      ? 'accent'
                      : p.status === 'connection_failed'
                        ? 'danger'
                        : p.status === 'awaiting_access' || p.status === 'integration_pending'
                          ? 'warning'
                          : 'default'
                }
              >
                {p.id === 'irys' && p.status === 'not_configured'
                  ? 'optional · not configured'
                  : p.status.replace(/_/g, ' ')}
              </Badge>
            </div>
          ))}
        </div>
      </Card>

      {/* Structured output & reliability summary */}
      {integrations?.structured_schemas && integrations.structured_schemas.length > 0 && (
        <Card className="p-4">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="font-semibold text-[#e6edf3]">Structured JSON Schemas &amp; Reliability</span>
            <span className="text-[#8b949e]">
              Timeout: <code className="font-mono text-[#c9d1d9]">{integrations.ai_timeout_seconds ?? 30}s</code> · Retries:{' '}
              <code className="font-mono text-[#c9d1d9]">{integrations.ai_max_retries ?? 2}</code>
            </span>
          </div>
          <div className="mt-2.5 flex flex-wrap gap-1.5">
            {integrations.structured_schemas.map((schema) => (
              <Badge key={schema} tone="accent" className="font-mono">
                {schema}
              </Badge>
            ))}
          </div>
        </Card>
      )}

      {/* Live Blackboard JSON inspector */}
      {swarmState && (
        <Card>
          <CardHeader
            title="Live Swarm Blackboard Packet"
            subtitle={`Current synthesis packet for ${analysis?.metadata.full_name}`}
          />
          <div className="p-4">
            <pre className="max-h-96 overflow-auto rounded-md border border-[#30363d] bg-[#0d1117] p-3 font-mono text-[11px] leading-5 text-[#c9d1d9]">
              {JSON.stringify(swarmState, null, 2)}
            </pre>
          </div>
        </Card>
      )}
    </div>
  );
}
