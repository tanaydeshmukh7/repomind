import { useCallback, useEffect, useState } from 'react';
import {
  Activity,
  CheckCircle2,
  Clock,
  Database,
  Layers,
  Loader2,
  RefreshCw,
  ShieldAlert,
  TriangleAlert,
} from 'lucide-react';
import { api } from '../services/api';
import type {
  BlackboardActivityResponse,
  BlackboardActivityResyncResponse,
  BlackboardInitResponse,
  BlackboardStatusResponse,
  BlackboardSyncResponse,
  IrysSwarmsTestResponse,
} from '../types';
import { Badge, Button, Card, CardHeader, ErrorBanner } from './ui';

function formatTs(ts: string | null): string {
  if (!ts) return 'Never';
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return ts;
  return d.toLocaleString();
}

function statusTone(status: string): 'default' | 'accent' | 'success' | 'warning' | 'danger' {
  switch (status) {
    case 'connected':
    case 'connected_read_write_verified':
    case 'synced':
    case 'completed':
      return 'success';
    case 'cached':
    case 'local_only':
    case 'configured':
    case 'configured_unverified':
    case 'connected_read_verified':
      return 'accent';
    case 'pending_remote_transport':
    case 'pending':
    case 'degraded':
    case 'partial':
    case 'awaiting_access':
    case 'schema_missing':
      return 'warning';
    case 'failed':
    case 'error':
    case 'connection_failed':
    case 'auth_failed':
    case 'permission_denied':
    case 'connection_error':
      return 'danger';
    default:
      return 'default';
  }
}

export function BlackboardStatusPanel() {
  const [bbStatus, setBbStatus] = useState<BlackboardStatusResponse | null>(null);
  const [activity, setActivity] = useState<BlackboardActivityResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [resyncingActivity, setResyncingActivity] = useState(false);
  const [initializing, setInitializing] = useState(false);
  const [testingIrys, setTestingIrys] = useState(false);
  const [testingSupabase, setTestingSupabase] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [syncResult, setSyncResult] = useState<BlackboardSyncResponse | null>(null);
  const [activityResyncResult, setActivityResyncResult] = useState<BlackboardActivityResyncResponse | null>(null);
  const [initResult, setInitResult] = useState<BlackboardInitResponse | null>(null);
  const [irysTestResult, setIrysTestResult] = useState<IrysSwarmsTestResponse | null>(null);
  const [supabaseTestResult, setSupabaseTestResult] = useState<BlackboardStatusResponse['supabase'] | null>(null);
  const [activeTab, setActiveTab] = useState<'executions' | 'sync_logs'>('executions');

  const loadAll = useCallback(async (isInitial = false) => {
    if (isInitial) {
      setLoading(true);
    } else {
      setRefreshing(true);
    }
    setError(null);
    try {
      const [statusData, activityData] = await Promise.all([
        api.getBlackboardStatus(true),
        api.getBlackboardActivity(40),
      ]);
      setBbStatus(statusData);
      setActivity(activityData);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to reach Blackboard status API.');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  const handleProbeMcp = async () => {
    setRefreshing(true);
    setError(null);
    try {
      const [statusData, activityData] = await Promise.all([
        api.getBlackboardStatus(true),
        api.getBlackboardActivity(40),
      ]);
      setBbStatus(statusData);
      setActivity(activityData);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Blackboard status probe failed.');
    } finally {
      setRefreshing(false);
    }
  };

  const handleInitialize = async () => {
    setInitializing(true);
    setError(null);
    setInitResult(null);
    try {
      const res = await api.initializeBlackboard({
        blackboard_id: bbStatus?.active_blackboard_id || undefined,
      });
      setInitResult(res);
      await handleProbeMcp();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Blackboard initialization failed.');
    } finally {
      setInitializing(false);
    }
  };

  const handleSync = async () => {
    setSyncing(true);
    setError(null);
    setSyncResult(null);
    try {
      const hasVerifiedBoard = bbStatus?.remote_board?.exists === true && Boolean(bbStatus?.active_blackboard_id);
      const res = await api.syncBlackboard(
        bbStatus?.active_blackboard_id || undefined,
        hasVerifiedBoard
      );
      setSyncResult(res);
      await handleProbeMcp();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Blackboard sync failed.');
    } finally {
      setSyncing(false);
    }
  };

  const handleResyncActivity = async (action: 'mark_synced' | 'clear' = 'mark_synced') => {
    setResyncingActivity(true);
    setError(null);
    setActivityResyncResult(null);
    try {
      const res = await api.resyncBlackboardActivity(
        action,
        bbStatus?.active_blackboard_id || undefined,
        true
      );
      setActivityResyncResult(res);
      await handleProbeMcp();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to resync historical activity logs.');
    } finally {
      setResyncingActivity(false);
    }
  };

  const handleTestIrysRuntime = async () => {
    setTestingIrys(true);
    setError(null);
    setIrysTestResult(null);
    try {
      const res = await api.testIrysSwarmsRuntime();
      setIrysTestResult(res);
      await handleProbeMcp();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Irys Stateful Swarms runtime test failed.');
    } finally {
      setTestingIrys(false);
    }
  };

  const handleTestSupabase = async () => {
    setTestingSupabase(true);
    setError(null);
    setSupabaseTestResult(null);
    try {
      const res = await api.testSupabaseConnection();
      setSupabaseTestResult(res);
      await handleProbeMcp();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Supabase connection test failed.');
    } finally {
      setTestingSupabase(false);
    }
  };

  useEffect(() => {
    loadAll(true);
  }, [loadAll]);

  const metricValue = (val: number | null | undefined) => (val === null || val === undefined ? '—' : String(val));

  const latestCompletedActivity = activity?.executions.find((ex) => ex.status === 'completed') || null;
  const lastIrysRunTs =
    bbStatus?.irys_stateful_swarms?.last_success_at ||
    bbStatus?.irys_stateful_swarms?.last_completed_execution_at ||
    latestCompletedActivity?.finished_at ||
    latestCompletedActivity?.started_at ||
    null;
  const lastIrysRunAgent = bbStatus?.irys_stateful_swarms?.last_success_at
    ? null
    : bbStatus?.irys_stateful_swarms?.last_completed_execution_agent ||
      latestCompletedActivity?.agent ||
      null;
  const failedNotFoundCount =
    activity?.failed_not_found_count ??
    (activity?.executions.filter(
      (ex) => ex.sync_status === 'failed' && Boolean(ex.error?.toLowerCase().includes('blackboard not found'))
    ).length || 0);

  return (
    <div className="space-y-5">
      {/* Blackboard Status Card */}
      <Card>
        <CardHeader
          title={
            <span className="inline-flex items-center gap-2">
              <Layers className="h-4 w-4 text-[#58a6ff]" />
              Unified Blackboard Status
            </span>
          }
          subtitle="Four separate integrations: Irys Stateful Swarms · Blackboard MCP · Supabase · Hosted Irys AI"
          action={
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="secondary" size="sm" onClick={handleProbeMcp} disabled={refreshing || loading || initializing}>
                <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? 'animate-spin' : ''}`} />
                Refresh &amp; Probe
              </Button>
              <Button
                variant="secondary"
                size="sm"
                onClick={handleInitialize}
                disabled={initializing || loading || !bbStatus || bbStatus.remote_board?.exists === true}
              >
                {initializing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Layers className="h-3.5 w-3.5" />}
                Initialize Board
              </Button>
              <Button variant="primary" size="sm" onClick={handleSync} disabled={syncing || loading || !bbStatus}>
                {syncing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Clock className="h-3.5 w-3.5" />}
                Sync Queue
              </Button>
            </div>
          }
        />

        <div className="space-y-4 p-4 text-xs">
          {error && <ErrorBanner message={error} onDismiss={() => setError(null)} />}

          {loading ? (
            <div className="flex items-center gap-2 py-4 text-[#8b949e]">
              <Loader2 className="h-4 w-4 animate-spin" />
              Loading live Blackboard status…
            </div>
          ) : !bbStatus ? (
            <div className="flex items-center gap-2 rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-3 text-[#8b949e]">
              <TriangleAlert className="h-4 w-4 text-[#e3b341]" />
              Disconnected — backend Blackboard status endpoint did not return data.
            </div>
          ) : (
            <>
              {/* Runtime mode & active ID */}
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
                <div className="rounded-md border border-[#30363d] bg-[#0d1117] p-3">
                  <div className="text-[11px] text-[#8b949e]">Runtime Mode</div>
                  <div className="mt-1 flex items-center gap-2">
                    <Badge tone={bbStatus.mode === 'deployed' ? 'accent' : 'default'}>
                      {bbStatus.mode === 'deployed' ? 'Deployed' : 'Local'}
                    </Badge>
                  </div>
                </div>
                <div className="rounded-md border border-[#30363d] bg-[#0d1117] p-3">
                  <div className="text-[11px] text-[#8b949e]">Active Blackboard ID</div>
                  <div className="mt-1 font-mono text-xs text-[#e6edf3]">
                    {bbStatus.active_blackboard_id || 'Unset'}
                  </div>
                  {bbStatus.remote_board && (
                    <div className="mt-1">
                      <Badge
                        tone={
                          bbStatus.remote_board.status === 'exists'
                            ? 'success'
                            : bbStatus.remote_board.status === 'missing' || bbStatus.remote_board.status === 'pending_remote_transport'
                              ? 'warning'
                              : 'default'
                        }
                      >
                        {bbStatus.remote_board.status.replace(/_/g, ' ')}
                      </Badge>
                    </div>
                  )}
                </div>
                <div className="rounded-md border border-[#30363d] bg-[#0d1117] p-3">
                  <div className="text-[11px] text-[#8b949e]">Last Successful Sync</div>
                  <div className="mt-1 text-xs text-[#e6edf3]">
                    {formatTs(bbStatus.sync.last_sync_at)}
                  </div>
                </div>
                <div className="rounded-md border border-[#30363d] bg-[#0d1117] p-3">
                  <div className="text-[11px] text-[#8b949e]">Sync State</div>
                  <div className="mt-1">
                    <Badge tone={statusTone(bbStatus.sync.state)}>
                      {bbStatus.sync.state.replace(/_/g, ' ')}
                    </Badge>
                  </div>
                </div>
              </div>

              {/* Four explicitly separated integration cards */}
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                <div className="rounded-md border border-[#30363d] bg-[#0d1117] p-3">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-[#e6edf3]">1. Irys Stateful Swarms (Gemini)</span>
                    <Badge tone={statusTone(bbStatus.irys_stateful_swarms?.status || 'disconnected')}>
                      {bbStatus.irys_stateful_swarms?.status_label || 'Disconnected'}
                    </Badge>
                  </div>
                  <p className="mt-1.5 text-[11px] text-[#8b949e]">
                    Gemini API:{' '}
                    <Badge
                      tone={
                        bbStatus.irys_stateful_swarms?.gemini.status === 'valid'
                          ? 'success'
                          : bbStatus.irys_stateful_swarms?.gemini.status === 'invalid'
                            ? 'danger'
                            : 'warning'
                      }
                    >
                      {bbStatus.irys_stateful_swarms?.gemini.status_label || 'Missing'}
                    </Badge>
                    {bbStatus.irys_stateful_swarms?.python_version
                      ? ` · Python ${bbStatus.irys_stateful_swarms.python_version}`
                      : ''}
                  </p>
                  <p className="mt-1 text-[11px] text-[#8b949e]">
                    Open-source <code className="font-mono text-[#c9d1d9]">dl1683/irys-stateful-swarms</code>
                    {lastIrysRunTs
                      ? ` · Last run: ${formatTs(lastIrysRunTs)}${lastIrysRunAgent ? ` (${lastIrysRunAgent})` : ''}`
                      : ' · Last run: Never'}
                  </p>
                  {bbStatus.irys_stateful_swarms?.error && (
                    <p className="mt-1 text-[11px] text-[#e3b341]">{bbStatus.irys_stateful_swarms.error}</p>
                  )}
                  <div className="mt-2">
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={handleTestIrysRuntime}
                      disabled={testingIrys || loading}
                    >
                      {testingIrys ? <Loader2 className="h-3 w-3 animate-spin" /> : <RefreshCw className="h-3 w-3" />}
                      Test Runtime &amp; Key
                    </Button>
                  </div>
                  {irysTestResult && (
                    <p className="mt-1.5 text-[11px] text-[#c9d1d9]">
                      <strong>{irysTestResult.status.replace(/_/g, ' ')}</strong> · docs discovered:{' '}
                      {irysTestResult.ingestion_test.documents_discovered} · {irysTestResult.note}
                    </p>
                  )}
                </div>

                <div className="rounded-md border border-[#30363d] bg-[#0d1117] p-3">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-[#e6edf3]">2. Blackboard MCP</span>
                    <Badge tone={statusTone(bbStatus.blackboard_mcp.status)}>
                      {bbStatus.blackboard_mcp.status.replace(/_/g, ' ')}
                    </Badge>
                  </div>
                  <p className="mt-1.5 text-[11px] text-[#8b949e]">
                    Transport: <code className="font-mono text-[#c9d1d9]">{bbStatus.blackboard_mcp.transport}</code>
                    {bbStatus.blackboard_mcp.connected ? ` · ${bbStatus.blackboard_mcp.tool_count} tools` : ''}
                  </p>
                  <p className="mt-1 text-[11px] text-[#8b949e]">
                    Deployment: <code className="font-mono text-[#c9d1d9]">{bbStatus.blackboard_mcp.deployment_status}</code>
                  </p>
                </div>

                <div className="rounded-md border border-[#30363d] bg-[#0d1117] p-3">
                  <div className="flex items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-1 font-semibold text-[#e6edf3]">
                      <Database className="h-3.5 w-3.5 text-[#58a6ff]" />
                      3. Supabase
                    </span>
                    <Badge tone={statusTone(bbStatus.supabase.status)}>
                      {bbStatus.supabase.status_label || bbStatus.supabase.status.replace(/_/g, ' ')}
                    </Badge>
                  </div>
                  <p className="mt-1.5 text-[11px] text-[#8b949e]">{bbStatus.supabase.note}</p>
                  <p className="mt-1 text-[11px] text-[#6e7681]">
                    Verified: {bbStatus.supabase.checked_at ? formatTs(bbStatus.supabase.checked_at) : 'Never'}
                    {bbStatus.supabase.key_kind && bbStatus.supabase.key_kind !== 'missing'
                      ? ` · Key: ${bbStatus.supabase.key_kind}`
                      : ''}
                  </p>
                  {bbStatus.supabase.error && (
                    <p className="mt-1 text-[11px] text-[#ffa198]">{bbStatus.supabase.error}</p>
                  )}
                  <div className="mt-2">
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={handleTestSupabase}
                      disabled={testingSupabase || loading}
                    >
                      {testingSupabase ? <Loader2 className="h-3 w-3 animate-spin" /> : <Database className="h-3 w-3" />}
                      Test Supabase Connection
                    </Button>
                  </div>
                  {supabaseTestResult && (
                    <p className="mt-1.5 text-[11px] text-[#c9d1d9]">
                      <strong>{supabaseTestResult.status_label || supabaseTestResult.status}</strong>
                      {supabaseTestResult.read_verified ? ' · read ✓' : ''}
                      {supabaseTestResult.write_verified ? ' · write/read-back ✓' : ''}
                      {supabaseTestResult.cleanup_verified ? ' · cleanup ✓' : ''}
                    </p>
                  )}
                </div>

                <div className="rounded-md border border-[#30363d] bg-[#0d1117] p-3">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-[#e6edf3]">4. Hosted Irys AI</span>
                    <Badge
                      tone={
                        bbStatus.hosted_irys_ai.connection_state === 'not_configured'
                          ? 'default'
                          : statusTone(bbStatus.hosted_irys_ai.connection_state)
                      }
                    >
                      {bbStatus.hosted_irys_ai.connection_state === 'not_configured'
                        ? 'Optional · Not configured'
                        : bbStatus.hosted_irys_ai.connection_state_label}
                    </Badge>
                  </div>
                  <p className="mt-1.5 text-[11px] text-[#8b949e]">
                    Optional commercial inference API (non-blocking) · Active workflows use{' '}
                    <code className="font-mono text-[#c9d1d9]">Irys Stateful Swarms (Gemini)</code> or configured{' '}
                    <code className="font-mono text-[#c9d1d9]">AI_PROVIDER</code>.
                  </p>
                </div>
              </div>

              {/* Real metrics only (— when unavailable) */}
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
                <div className="rounded-md border border-[#21262d] bg-[#0d1117] px-3 py-2.5">
                  <div className="text-[11px] text-[#8b949e]">Documents</div>
                  <div className="mt-0.5 font-mono text-sm font-semibold text-[#e6edf3]">
                    {metricValue(bbStatus.metrics.documents_count)}
                  </div>
                </div>
                <div className="rounded-md border border-[#21262d] bg-[#0d1117] px-3 py-2.5">
                  <div className="text-[11px] text-[#8b949e]">Persisted Entries</div>
                  <div className="mt-0.5 font-mono text-sm font-semibold text-[#e6edf3]">
                    {metricValue(bbStatus.metrics.persisted_entries)}
                  </div>
                </div>
                <div className="rounded-md border border-[#21262d] bg-[#0d1117] px-3 py-2.5">
                  <div className="text-[11px] text-[#8b949e]">Open Signals</div>
                  <div className="mt-0.5 font-mono text-sm font-semibold text-[#e6edf3]">
                    {metricValue(bbStatus.metrics.open_signals)}
                  </div>
                </div>
                <div className="rounded-md border border-[#21262d] bg-[#0d1117] px-3 py-2.5">
                  <div className="text-[11px] text-[#8b949e]">Disputed Entries</div>
                  <div className="mt-0.5 font-mono text-sm font-semibold text-[#e6edf3]">
                    {metricValue(bbStatus.metrics.disputed_entries)}
                  </div>
                </div>
                <div className="rounded-md border border-[#21262d] bg-[#0d1117] px-3 py-2.5">
                  <div className="text-[11px] text-[#8b949e]">Pending Sync Ops</div>
                  <div className="mt-0.5 font-mono text-sm font-semibold text-[#e6edf3]">
                    {bbStatus.metrics.pending_sync_ops}
                  </div>
                </div>
              </div>

              {/* Security boundary note */}
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-2 text-[11px] text-[#8b949e]">
                <span className="inline-flex items-center gap-1.5">
                  <ShieldAlert className="h-3.5 w-3.5 text-[#e3b341]" />
                  Auth required: <code className="font-mono text-[#c9d1d9]">{bbStatus.security.auth_required ? 'yes' : 'no (local dev)'}</code> · Rate limit: <code className="font-mono text-[#c9d1d9]">{bbStatus.security.rate_limit_per_min}/min</code> ({bbStatus.security.rate_limit_scope})
                </span>
                <Badge tone="warning">
                  {bbStatus.security.multi_tenant_isolated ? 'Multi-tenant' : 'Not multi-tenant isolated'}
                </Badge>
              </div>

              {initResult && (
                <div className="flex flex-wrap items-center gap-2 rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-2 text-[11px] text-[#c9d1d9]">
                  {initResult.verified ? (
                    <CheckCircle2 className="h-3.5 w-3.5 text-[#3fb950]" />
                  ) : (
                    <TriangleAlert className="h-3.5 w-3.5 text-[#e3b341]" />
                  )}
                  <span>
                    Init result: <strong>{initResult.status.replace(/_/g, ' ')}</strong>
                    {initResult.blackboard_id ? ` · board ${initResult.blackboard_id}` : ''}
                    {initResult.verified ? ' (verified)' : ''}
                    {initResult.error ? ` — ${initResult.error}` : ''}
                  </span>
                </div>
              )}

              {syncResult && (
                <div className="flex flex-wrap items-center gap-2 rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-2 text-[11px] text-[#c9d1d9]">
                  {syncResult.status === 'synced' ? (
                    <CheckCircle2 className="h-3.5 w-3.5 text-[#3fb950]" />
                  ) : (
                    <TriangleAlert className="h-3.5 w-3.5 text-[#e3b341]" />
                  )}
                  <span>
                    Sync result: <strong>{syncResult.status.replace(/_/g, ' ')}</strong> · synced {syncResult.synced_entries}, skipped {syncResult.skipped_duplicates} duplicate(s), {syncResult.remaining_pending} pending
                    {syncResult.error ? ` — ${syncResult.error}` : ''}
                  </span>
                </div>
              )}

              {bbStatus.recent_errors.length > 0 && (
                <div className="rounded-md border border-[#f85149]/40 bg-[#f85149]/10 p-3 text-[11px] text-[#ffa198]">
                  <div className="font-semibold">
                    {bbStatus.blackboard_mcp.connected && bbStatus.sync.pending_ops > 0
                      ? 'Last Sync Error (MCP is connected — click Sync Queue to replay pending ops)'
                      : 'Recent Errors / Notices'}
                  </div>
                  <ul className="mt-1 list-disc space-y-0.5 pl-4">
                    {bbStatus.recent_errors.map((e, i) => (
                      <li key={i}>{e}</li>
                    ))}
                  </ul>
                </div>
              )}
            </>
          )}
        </div>
      </Card>

      {/* Persistent Analysis Activity Panel */}
      <Card>
        <CardHeader
          title={
            <span className="inline-flex items-center gap-2">
              <Activity className="h-4 w-4 text-[#58a6ff]" />
              Persistent Analysis Activity
            </span>
          }
          subtitle="Real persisted AgentExecution audit trail and synchronization logs"
          action={
            <div className="flex flex-wrap items-center gap-2">
              {failedNotFoundCount > 0 && (
                <>
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() => handleResyncActivity('mark_synced')}
                    disabled={resyncingActivity || loading}
                  >
                    {resyncingActivity ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <RefreshCw className="h-3 w-3" />
                    )}
                    Resync Failed ({failedNotFoundCount})
                  </Button>
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() => handleResyncActivity('clear')}
                    disabled={resyncingActivity || loading}
                  >
                    Clear Stale
                  </Button>
                </>
              )}
              <div className="flex items-center gap-1 rounded-md border border-[#30363d] bg-[#0d1117] p-0.5 text-[11px]">
                <button
                  type="button"
                  onClick={() => setActiveTab('executions')}
                  className={`rounded px-2 py-1 ${activeTab === 'executions' ? 'bg-[#21262d] text-[#e6edf3]' : 'text-[#8b949e] hover:text-[#e6edf3]'}`}
                >
                  Agents ({activity?.total_executions ?? 0})
                </button>
                <button
                  type="button"
                  onClick={() => setActiveTab('sync_logs')}
                  className={`rounded px-2 py-1 ${activeTab === 'sync_logs' ? 'bg-[#21262d] text-[#e6edf3]' : 'text-[#8b949e] hover:text-[#e6edf3]'}`}
                >
                  Sync Logs ({activity?.total_sync_logs ?? 0})
                </button>
              </div>
            </div>
          }
        />

        <div className="space-y-3 p-4 text-xs">
          {activityResyncResult && (
            <div className="flex flex-wrap items-center gap-2 rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-2 text-[11px] text-[#c9d1d9]">
              <CheckCircle2 className="h-3.5 w-3.5 text-[#3fb950]" />
              <span>
                Activity resync ({activityResyncResult.action}): reconciled{' '}
                <strong>{activityResyncResult.reconciled_executions}</strong> record(s), cleared{' '}
                <strong>{activityResyncResult.cleared_logs}</strong> stale log(s),{' '}
                {activityResyncResult.remaining_pending} pending op(s).
                {activityResyncResult.error ? ` — ${activityResyncResult.error}` : ''}
              </span>
            </div>
          )}
          {loading ? (
            <div className="flex items-center gap-2 py-3 text-[#8b949e]">
              <Loader2 className="h-4 w-4 animate-spin" />
              Loading persisted activity…
            </div>
          ) : !activity ? (
            <p className="text-[#8b949e]">Activity data unavailable while disconnected.</p>
          ) : activeTab === 'executions' ? (
            activity.executions.length === 0 ? (
              <p className="rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-4 text-center text-[#8b949e]">
                No agent executions recorded yet. Run an analysis, code explanation, bug scan, contributions lookup, or chat query to populate real activity.
              </p>
            ) : (
              <div className="divide-y divide-[#21262d] rounded-md border border-[#30363d] bg-[#0d1117]">
                {activity.executions.map((ex) => (
                  <div key={ex.execution_id} className="flex flex-wrap items-start justify-between gap-2 px-3 py-2.5">
                    <div className="space-y-0.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold text-[#e6edf3]">{ex.agent}</span>
                        <Badge tone={statusTone(ex.status)}>{ex.status}</Badge>
                        <Badge tone={statusTone(ex.sync_status)}>{ex.sync_status.replace(/_/g, ' ')}</Badge>
                      </div>
                      <div className="text-[11px] text-[#8b949e]">
                        <code className="font-mono text-[#c9d1d9]">{ex.repo_key}</code> · {ex.operation} · {ex.findings_count} finding(s) · {ex.duration_ms.toFixed(1)} ms
                      </div>
                      {ex.error && <div className="text-[11px] text-[#ffa198]">{ex.error}</div>}
                    </div>
                    <div className="text-right text-[11px] text-[#6e7681]">
                      <div>{formatTs(ex.finished_at || ex.started_at)}</div>
                      {ex.blackboard_id && <div className="font-mono">{ex.blackboard_id}</div>}
                    </div>
                  </div>
                ))}
              </div>
            )
          ) : activity.sync_logs.length === 0 ? (
            <p className="rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-4 text-center text-[#8b949e]">
              No synchronization log entries recorded yet.
            </p>
          ) : (
            <div className="divide-y divide-[#21262d] rounded-md border border-[#30363d] bg-[#0d1117]">
              {activity.sync_logs.map((log, idx) => (
                <div key={`${log.timestamp}-${idx}`} className="flex flex-wrap items-start justify-between gap-2 px-3 py-2">
                  <div>
                    <div className="flex items-center gap-2">
                      <Badge tone={log.level === 'error' ? 'danger' : log.level === 'warning' ? 'warning' : 'accent'}>
                        {log.level}
                      </Badge>
                      <code className="font-mono text-[11px] text-[#e6edf3]">{log.event}</code>
                    </div>
                    <p className="mt-0.5 text-[11px] text-[#8b949e]">{log.detail}</p>
                  </div>
                  <span className="text-[11px] text-[#6e7681]">{formatTs(log.timestamp)}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      </Card>
    </div>
  );
}
