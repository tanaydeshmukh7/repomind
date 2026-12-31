import type {
  AnalyzeRepoResponse,
  BlackboardActivityResponse,
  BlackboardActivityResyncResponse,
  BlackboardInitResponse,
  BlackboardStatusResponse,
  BlackboardSyncResponse,
  BugScanResponse,
  ChatResponse,
  CompareResponse,
  ContributionsResponse,
  ExplainResponse,
  ExplanationLevel,
  FileContentResponse,
  IntegrationStatus,
  IrysSwarmsRuntimeStatus,
  IrysSwarmsTestResponse,
} from '../types';

const API_BASE = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '');

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: {
      'Content-Type': 'application/json',
      ...(init?.headers || {}),
    },
    ...init,
  });

  if (!res.ok) {
    let message = `Request failed with status ${res.status}`;
    try {
      const data = await res.json();
      if (typeof data?.detail === 'string') {
        message = data.detail;
      } else if (Array.isArray(data?.detail) && data.detail[0]?.msg) {
        message = data.detail[0].msg;
      }
    } catch {
      // Fallback to status message
    }
    throw new Error(message);
  }
  return res.json() as Promise<T>;
}

export const api = {
  health: () => request<{ status: string; provider: string; state_backend: string }>('/api/health'),

  getIntegrationStatus: () => request<IntegrationStatus>('/api/integrations/status'),

  analyzeRepo: (url: string, forceRefresh = false) =>
    request<AnalyzeRepoResponse>('/api/repos/analyze', {
      method: 'POST',
      body: JSON.stringify({ url, force_refresh: forceRefresh }),
    }),

  getFile: (repoUrl: string, path: string, ref?: string) => {
    const params = new URLSearchParams({ repo_url: repoUrl, path });
    if (ref) params.set('ref', ref);
    return request<FileContentResponse>(`/api/repos/file?${params.toString()}`);
  },

  explainCode: (payload: {
    repo_url: string;
    file_path: string;
    symbol?: string | null;
    level: ExplanationLevel;
    force_refresh?: boolean;
  }) =>
    request<ExplainResponse>('/api/explain', {
      method: 'POST',
      body: JSON.stringify({
        repo_url: payload.repo_url,
        file_path: payload.file_path,
        symbol: payload.symbol || null,
        level: payload.level,
        force_refresh: Boolean(payload.force_refresh),
      }),
    }),

  scanBugs: (repoUrl: string, filePaths: string[], forceRefresh = false) =>
    request<BugScanResponse>('/api/bugs/scan', {
      method: 'POST',
      body: JSON.stringify({
        repo_url: repoUrl,
        file_paths: filePaths,
        force_refresh: forceRefresh,
      }),
    }),

  getContributions: (repoUrl: string, forceRefresh = false) => {
    const params = new URLSearchParams({
      repo_url: repoUrl,
      force_refresh: String(forceRefresh),
    });
    return request<ContributionsResponse>(`/api/contributions?${params.toString()}`);
  },

  chat: (payload: {
    repo_url: string;
    message: string;
    session_id: string;
    history: { role: 'user' | 'assistant'; content: string }[];
    focus_files?: string[];
  }) =>
    request<ChatResponse>('/api/chat', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  getSwarmState: (repoUrl: string) => {
    const params = new URLSearchParams({ repo_url: repoUrl });
    return request<{ summary: Record<string, unknown>; synthesis_packet: Record<string, unknown> }>(
      `/api/swarm/state?${params.toString()}`
    );
  },

  compareProviders: (payload: { repo_url: string; question: string; focus_files?: string[] }) =>
    request<CompareResponse>('/api/compare', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  getBlackboardStatus: (probeMcp = true) => {
    const params = new URLSearchParams({ probe_mcp: String(probeMcp) });
    return request<BlackboardStatusResponse>(`/api/blackboard/status?${params.toString()}`);
  },

  getBlackboardActivity: (limit = 50) => {
    const params = new URLSearchParams({ limit: String(limit) });
    return request<BlackboardActivityResponse>(`/api/blackboard/activity?${params.toString()}`);
  },

  initializeBlackboard: (payload?: { task?: string; blackboard_id?: string }) =>
    request<BlackboardInitResponse>('/api/blackboard/initialize', {
      method: 'POST',
      body: JSON.stringify({
        confirm: true,
        task: payload?.task || 'RepoMind — Local Repository Intelligence Blackboard',
        ...(payload?.blackboard_id ? { blackboard_id: payload.blackboard_id } : {}),
      }),
    }),

  syncBlackboard: (blackboardId?: string, retargetToActive = false) =>
    request<BlackboardSyncResponse>('/api/blackboard/sync', {
      method: 'POST',
      body: JSON.stringify({
        ...(blackboardId ? { blackboard_id: blackboardId } : {}),
        retarget_to_active: retargetToActive,
      }),
    }),

  resyncBlackboardActivity: (
    action: 'mark_synced' | 'clear' = 'mark_synced',
    blackboardId?: string,
    clearStaleLogs = true
  ) =>
    request<BlackboardActivityResyncResponse>('/api/blackboard/activity/resync', {
      method: 'POST',
      body: JSON.stringify({
        action,
        ...(blackboardId ? { blackboard_id: blackboardId } : {}),
        clear_stale_logs: clearStaleLogs,
      }),
    }),

  getIrysSwarmsStatus: (probe = true, verifyGemini = false) => {
    const params = new URLSearchParams({
      probe: String(probe),
      verify_gemini: String(verifyGemini),
    });
    return request<IrysSwarmsRuntimeStatus>(`/api/irys-swarms/status?${params.toString()}`);
  },

  testIrysSwarmsRuntime: () =>
    request<IrysSwarmsTestResponse>('/api/irys-swarms/test', {
      method: 'POST',
    }),

  getSupabaseStatus: () =>
    request<BlackboardStatusResponse['supabase']>('/api/supabase/status'),

  testSupabaseConnection: () =>
    request<BlackboardStatusResponse['supabase']>('/api/supabase/test', {
      method: 'POST',
    }),
};
