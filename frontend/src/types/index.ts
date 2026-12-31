export type ExplanationLevel = 'beginner' | 'advanced';
export type SeverityLevel = 'high' | 'medium' | 'low' | 'info';
export type VerificationStatus = 'verified_static' | 'ai_suggestion' | 'heuristic_suggestion';

export interface RepoMetadata {
  repo_key: string;
  owner: string;
  name: string;
  full_name: string;
  url: string;
  description: string | null;
  stars: number;
  forks: number;
  open_issues_count: number;
  watchers: number;
  language: string | null;
  languages: Record<string, number>;
  default_branch: string;
  license: string | null;
  topics: string[];
  updated_at: string | null;
  pushed_at: string | null;
  created_at: string | null;
  size_kb: number;
  avatar_url: string | null;
  homepage: string | null;
  is_fork: boolean;
}

export interface TreeNode {
  path: string;
  name: string;
  type: 'blob' | 'tree';
  size: number | null;
  sha: string | null;
  extension: string | null;
}

export interface ArchitectureNode {
  id: string;
  label: string;
  layer: 'entry' | 'frontend' | 'backend' | 'agents' | 'data' | 'config' | 'tests' | 'docs' | 'other';
  description: string;
  file_count: number;
  sample_files: string[];
}

export interface ArchitectureEdge {
  source: string;
  target: string;
  label: string;
}

export interface ArchitectureSummary {
  pattern: string;
  summary: string;
  entry_points: string[];
  key_directories: string[];
  frameworks: string[];
  nodes: ArchitectureNode[];
  edges: ArchitectureEdge[];
}

export interface BlackboardRecord {
  id: string;
  kind: 'observation' | 'analysis' | 'finding' | 'recommendation' | 'open_question' | 'synthesis';
  agent: string;
  summary: string;
  source_file: string | null;
  source_sha: string | null;
  line_range: string | null;
  verification_status: VerificationStatus;
  payload: Record<string, unknown>;
  timestamp: string;
}

export interface BlackboardSummary {
  repo_key: string;
  state_backend: 'local_blackboard' | 'supabase';
  mode: string;
  irys_hosted_api: string;
  iteration: number;
  cached_files_count: number;
  record_count: number;
  records_by_kind: Record<string, number>;
  updated_at: string;
  recent_records: BlackboardRecord[];
}

export interface RepoStats {
  total_files: number;
  total_directories: number;
  code_files: number;
  test_files: number;
  doc_files: number;
  total_bytes: number;
  top_extensions: { extension: string; count: number }[];
  language_breakdown: { language: string; bytes: number; percent: number }[];
}

export interface AnalyzeRepoResponse {
  metadata: RepoMetadata;
  readme: string;
  tree: TreeNode[];
  tree_truncated: boolean;
  architecture: ArchitectureSummary;
  research_brief: string;
  stats: RepoStats;
  blackboard_summary: BlackboardSummary;
  provider: string;
  cached: boolean;
  fallback_reason?: string | null;
  warnings?: string[];
}

export interface FileContentResponse {
  repo_key: string;
  path: string;
  name: string;
  sha: string;
  size: number;
  language: string;
  content: string;
  html_url: string | null;
  lines: number;
  functions: string[];
  truncated: boolean;
}

export interface ExplainResponse {
  repo_key: string;
  file_path: string;
  symbol: string | null;
  level: ExplanationLevel;
  purpose: string;
  summary: string;
  dependencies: string[];
  execution_flow: string[];
  key_symbols: { name: string; kind: string; line: string; detail: string }[];
  tips: string[];
  provider: string;
  verification_status: VerificationStatus;
  cached: boolean;
  blackboard_iteration: number;
  source_sha: string | null;
}

export interface BugFinding {
  id: string;
  severity: SeverityLevel;
  category: string;
  title: string;
  file_path: string;
  line_start: number;
  line_end: number | null;
  snippet: string | null;
  explanation: string;
  suggestion: string;
  verification_status: VerificationStatus;
  agent: string;
}

export interface BugScanResponse {
  repo_key: string;
  scanned_files: string[];
  skipped_cached_files: string[];
  findings: BugFinding[];
  summary: Record<string, number>;
  provider: string;
  note: string;
  blackboard_iteration: number;
}

export interface GitHubIssue {
  number: number;
  title: string;
  state: string;
  html_url: string;
  labels: string[];
  comments: number;
  created_at: string | null;
  updated_at: string | null;
  author: string | null;
  body_preview: string;
  is_beginner_friendly: boolean;
  difficulty: 'good-first' | 'moderate' | 'advanced';
}

export interface ContributionIdea {
  title: string;
  category: string;
  difficulty: 'beginner' | 'intermediate' | 'advanced';
  impact: 'high' | 'medium' | 'low';
  rationale: string;
  target_files: string[];
  verification_status: VerificationStatus;
}

export interface RoadmapStep {
  step: number;
  title: string;
  description: string;
  estimated_effort: string;
  action_items: string[];
}

export interface ContributionsResponse {
  repo_key: string;
  issues: GitHubIssue[];
  beginner_friendly_issues: GitHubIssue[];
  recommendations: ContributionIdea[];
  roadmap: RoadmapStep[];
  provider: string;
  blackboard_iteration: number;
}

export interface SourceReference {
  file_path: string;
  reason: string;
  html_url: string | null;
  line_hint: number | null;
}

export interface ChatResponse {
  repo_key: string;
  session_id: string;
  reply: string;
  sources: SourceReference[];
  code_example: string | null;
  provider: string;
  verification_status: VerificationStatus;
  blackboard_iteration: number;
  agent_trace: string[];
}

export interface ChatTurn {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  sources?: SourceReference[];
  code_example?: string | null;
  provider?: string;
  verification_status?: VerificationStatus;
  agent_trace?: string[];
  timestamp: string;
}

export type IrysConnectionState =
  | 'not_configured'
  | 'awaiting_access'
  | 'configured'
  | 'connected'
  | 'connection_failed';

export interface IrysUseCaseInfo {
  id: string;
  title: string;
  description: string;
  status: 'interface_ready_pending_api' | 'active_local_blackboard';
  routing_status?:
    | 'active_local_blackboard'
    | 'active_provider'
    | 'active_swarms_gemini'
    | 'pending_api'
    | 'optional_pending_api';
  routed_via?: string | null;
  routing_label?: string;
}

export interface IrysDetails {
  connection_state: IrysConnectionState;
  connection_state_label: string;
  api_key_set: boolean;
  base_url_set: boolean;
  base_url_valid: boolean;
  model_configured: boolean;
  model_name: string | null;
  protocol_verified: boolean;
  timeout_seconds: number;
  portal_url: string;
  reference_repo: string;
  pending_requirements: string[];
  use_cases: IrysUseCaseInfo[];
  last_error: string | null;
  hosted_irys_optional?: boolean;
  active_ai_route?: string | null;
  irys_swarms_configured?: boolean;
  irys_swarms_gemini_ready?: boolean;
}

export interface TokenUsageInfo {
  prompt_tokens: number | null;
  completion_tokens: number | null;
  total_tokens: number | null;
  exposed_by_provider: boolean;
}

export interface ProviderComparisonEntry {
  provider: string;
  label: string;
  status: 'completed' | 'pending' | 'failed';
  latency_ms: number;
  response: string | null;
  sources: SourceReference[];
  source_accuracy: number | null;
  response_quality_heuristic: number | null;
  token_usage: TokenUsageInfo;
  verification_status: VerificationStatus | null;
  note: string | null;
}

export interface CompareResponse {
  repo_key: string;
  question: string;
  fetched_files: string[];
  local_result: ProviderComparisonEntry;
  irys_result: ProviderComparisonEntry;
  irys_connection_state: IrysConnectionState;
  irys_connection_state_label: string;
  metrics_note: string;
}

export interface IntegrationStatus {
  active_provider: string;
  provider_label: string;
  provider_mode: 'live_llm' | 'local_heuristic' | 'awaiting_credentials';
  github_token_configured: boolean;
  github_rate_limit_hint: string;
  supabase_configured: boolean;
  irys_api_configured: boolean;
  irys_api_status:
    | 'integration_pending'
    | 'unverified_not_configured'
    | 'credentials_provided_unverified';
  irys_connection_state?: IrysConnectionState;
  irys_connection_state_label?: string;
  irys_details?: IrysDetails;
  irys_note: string;
  state_backend: 'local_blackboard' | 'supabase';
  structured_outputs_enabled?: boolean;
  structured_schemas?: string[];
  ai_timeout_seconds?: number;
  ai_max_retries?: number;
  available_providers: {
    id: string;
    label: string;
    configured: boolean;
    status: string;
    model?: string;
    description: string;
  }[];
}

export interface AgentExecutionItem {
  execution_id: string;
  agent: string;
  repo_key: string;
  blackboard_id: string | null;
  operation: string;
  status: 'completed' | 'cached' | 'failed' | 'skipped';
  findings_count: number;
  persisted: boolean;
  sync_status: 'synced' | 'local_only' | 'pending' | 'failed' | 'skipped';
  provider: string;
  error: string | null;
  started_at: string;
  finished_at: string | null;
  duration_ms: number;
}

export interface SyncLogItem {
  timestamp: string;
  level: 'info' | 'warning' | 'error';
  event: string;
  blackboard_id: string | null;
  detail: string;
}

export interface IrysSwarmsRuntimeStatus {
  integration: string;
  official_repo: string;
  note: string;
  enabled: boolean;
  status: 'connected' | 'disconnected' | 'disabled';
  status_label: string;
  available: boolean;
  initialized: boolean;
  python_version: string | null;
  verified_modules: string[];
  models: {
    worker: string;
    synthesis: string;
    reviewer: string;
  };
  gemini: {
    configured: boolean;
    status: 'missing' | 'valid' | 'invalid' | 'unverified';
    status_label: string;
    checked_at: string | null;
    error: string | null;
  };
  timeout_seconds: number;
  last_success_at: string | null;
  last_task_id: string | null;
  last_completed_execution_at?: string | null;
  last_completed_execution_agent?: string | null;
  error: string | null;
}

export interface IrysSwarmsTestResponse {
  ok: boolean;
  connected: boolean;
  status: string;
  runtime_probe: {
    installed: boolean;
    cli_ready: boolean;
    python_version: string | null;
    verified_modules: string[];
    error: string | null;
  };
  ingestion_test: {
    ok: boolean;
    documents_discovered: number;
    error: string | null;
  };
  gemini: IrysSwarmsRuntimeStatus['gemini'];
  real_inference_executed: boolean;
  note: string;
}

export interface BlackboardStatusResponse {
  mode: 'local' | 'deployed';
  active_blackboard_id: string | null;
  blackboard_mcp: {
    enabled: boolean;
    status: string;
    connected: boolean;
    transport: string;
    deployment_status: string;
    tool_count: number;
    error: string | null;
  };
  local_blackboard: {
    status: string;
    available: boolean;
    transport: string;
  };
  supabase: {
    configured: boolean;
    status:
      | 'not_configured'
      | 'configured_unverified'
      | 'connected_read_verified'
      | 'connected_read_write_verified'
      | 'auth_failed'
      | 'permission_denied'
      | 'schema_missing'
      | 'connection_error';
    status_label?: string;
    key_kind?: string;
    read_verified?: boolean;
    write_verified?: boolean;
    cleanup_verified?: boolean;
    tables: string[];
    table_checks?: Record<string, { ok: boolean; status_code: number | null; error: string | null }>;
    checked_at?: string | null;
    error?: string | null;
    note: string;
  };
  hosted_irys_ai: {
    connection_state: IrysConnectionState;
    connection_state_label: string;
    api_key_set: boolean;
    base_url_set: boolean;
    protocol_verified: boolean;
    portal_url: string;
  };
  irys_stateful_swarms?: IrysSwarmsRuntimeStatus;
  sync: {
    state: string;
    last_sync_at: string | null;
    pending_ops: number;
    synced_ops: number;
    failed_ops: number;
    conflict_count: number;
    last_error: string | null;
  };
  metrics: {
    persisted_entries: number | null;
    documents_count?: number | null;
    open_signals: number | null;
    disputed_entries: number | null;
    pending_sync_ops: number;
  };
  remote_board?: {
    configured_id: string | null;
    exists: boolean | null;
    status: string;
  };
  recent_errors: string[];
  security: {
    auth_required: boolean;
    auth_configured: boolean;
    rate_limit_per_min: number;
    rate_limit_scope: string;
    multi_tenant_isolated: boolean;
    production_ready: boolean;
  };
}

export interface BlackboardActivityResponse {
  executions: AgentExecutionItem[];
  sync_logs: SyncLogItem[];
  total_executions: number;
  total_sync_logs: number;
  pending_sync_ops: number;
  failed_sync_count?: number;
  failed_not_found_count?: number;
}

export interface BlackboardActivityResyncResponse {
  status: string;
  action: string;
  active_blackboard_id: string | null;
  synced_entries: number;
  skipped_duplicates: number;
  remaining_pending: number;
  reconciled_executions: number;
  cleared_logs: number;
  remaining_failed_executions: number;
  error: string | null;
}

export interface BlackboardSyncResponse {
  status: string;
  synced_entries: number;
  skipped_duplicates: number;
  conflicts: Record<string, unknown>[];
  failed_ops: number;
  remaining_pending: number;
  error: string | null;
  sync_status: BlackboardStatusResponse['sync'];
}

export interface BlackboardInitResponse {
  status: string;
  blackboard_id: string | null;
  verified: boolean;
  existed: boolean;
  documents_count?: number;
  entries_count?: number;
  signals_count?: number;
  error: string | null;
}
