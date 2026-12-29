import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { api } from '../services/api';
import type {
  AnalyzeRepoResponse,
  BugScanResponse,
  ChatTurn,
  ContributionsResponse,
  IntegrationStatus,
} from '../types';

interface RepoContextValue {
  repoUrl: string;
  analysis: AnalyzeRepoResponse | null;
  analyzing: boolean;
  error: string | null;
  selectedFile: string | null;
  setSelectedFile: (path: string | null) => void;
  recentRepos: string[];
  integrations: IntegrationStatus | null;
  contributions: ContributionsResponse | null;
  setContributions: (data: ContributionsResponse | null) => void;
  bugReport: BugScanResponse | null;
  setBugReport: (data: BugScanResponse | null) => void;
  chatMessages: ChatTurn[];
  setChatMessages: React.Dispatch<React.SetStateAction<ChatTurn[]>>;
  analyze: (url: string, forceRefresh?: boolean) => Promise<AnalyzeRepoResponse | null>;
  clearError: () => void;
  refreshIntegrations: () => Promise<void>;
}

const RepoContext = createContext<RepoContextValue | null>(null);
const RECENT_KEY = 'repomind.recentRepos';
const LAST_URL_KEY = 'repomind.lastRepoUrl';
const SESSION_KEY = 'repomind.session.v1';
const SESSION_VERSION = 1;
const MAX_TREE_NODES = 1000;
const MAX_README_CHARS = 40000;
const MAX_CHAT_TURNS = 30;

interface StoredSession {
  version: number;
  repoUrl: string;
  selectedFile: string | null;
  analysis: AnalyzeRepoResponse | null;
  contributions: ContributionsResponse | null;
  bugReport: BugScanResponse | null;
  chatMessages: ChatTurn[];
}

function loadStoredSession(): Partial<StoredSession> {
  try {
    const raw = localStorage.getItem(SESSION_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as Partial<StoredSession>;
    if (!parsed || typeof parsed !== 'object' || parsed.version !== SESSION_VERSION) {
      localStorage.removeItem(SESSION_KEY);
      return {};
    }
    const validAnalysis =
      parsed.analysis &&
      typeof parsed.analysis === 'object' &&
      parsed.analysis.metadata &&
      typeof parsed.analysis.metadata.repo_key === 'string' &&
      Array.isArray(parsed.analysis.tree)
        ? parsed.analysis
        : null;
    if (parsed.analysis && !validAnalysis) {
      localStorage.removeItem(SESSION_KEY);
      return {};
    }
    return {
      repoUrl: typeof parsed.repoUrl === 'string' ? parsed.repoUrl : '',
      selectedFile: typeof parsed.selectedFile === 'string' ? parsed.selectedFile : null,
      analysis: validAnalysis,
      contributions:
        parsed.contributions &&
        typeof parsed.contributions === 'object' &&
        Array.isArray(parsed.contributions.issues)
          ? parsed.contributions
          : null,
      bugReport:
        parsed.bugReport &&
        typeof parsed.bugReport === 'object' &&
        Array.isArray(parsed.bugReport.findings)
          ? parsed.bugReport
          : null,
      chatMessages: Array.isArray(parsed.chatMessages) ? parsed.chatMessages.slice(-MAX_CHAT_TURNS) : [],
    };
  } catch {
    try {
      localStorage.removeItem(SESSION_KEY);
    } catch {
      // Storage unavailable
    }
    return {};
  }
}

function saveStoredSession(snapshot: Omit<StoredSession, 'version'>): void {
  try {
    if (!snapshot.analysis) {
      localStorage.removeItem(SESSION_KEY);
      return;
    }
    const compactAnalysis: AnalyzeRepoResponse = {
      ...snapshot.analysis,
      readme: (snapshot.analysis.readme || '').slice(0, MAX_README_CHARS),
      tree: snapshot.analysis.tree.slice(0, MAX_TREE_NODES),
      tree_truncated:
        snapshot.analysis.tree_truncated || snapshot.analysis.tree.length > MAX_TREE_NODES,
    };
    const payload: StoredSession = {
      version: SESSION_VERSION,
      repoUrl: snapshot.repoUrl,
      selectedFile: snapshot.selectedFile,
      analysis: compactAnalysis,
      contributions: snapshot.contributions,
      bugReport: snapshot.bugReport,
      chatMessages: snapshot.chatMessages.slice(-MAX_CHAT_TURNS),
    };
    localStorage.setItem(SESSION_KEY, JSON.stringify(payload));
  } catch {
    // QuotaExceededError or blocked storage must never break active analysis
  }
}

export function RepoProvider({ children }: { children: React.ReactNode }) {
  const initialSession = useState<Partial<StoredSession>>(() => loadStoredSession())[0];

  const [repoUrl, setRepoUrl] = useState<string>(
    () => initialSession.repoUrl || localStorage.getItem(LAST_URL_KEY) || ''
  );
  const [analysis, setAnalysis] = useState<AnalyzeRepoResponse | null>(
    () => initialSession.analysis || null
  );
  const [analyzing, setAnalyzing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selectedFile, setSelectedFile] = useState<string | null>(
    () => initialSession.selectedFile || null
  );
  const [integrations, setIntegrations] = useState<IntegrationStatus | null>(null);
  const [contributions, setContributions] = useState<ContributionsResponse | null>(
    () => initialSession.contributions || null
  );
  const [bugReport, setBugReport] = useState<BugScanResponse | null>(
    () => initialSession.bugReport || null
  );
  const [chatMessages, setChatMessages] = useState<ChatTurn[]>(
    () => initialSession.chatMessages || []
  );
  const [recentRepos, setRecentRepos] = useState<string[]>(() => {
    try {
      const saved = localStorage.getItem(RECENT_KEY);
      const parsed = saved ? JSON.parse(saved) : [];
      return Array.isArray(parsed) ? parsed.filter((u): u is string => typeof u === 'string') : [];
    } catch {
      return [];
    }
  });

  const refreshIntegrations = useCallback(async () => {
    try {
      const status = await api.getIntegrationStatus();
      setIntegrations(status);
    } catch {
      // Backend might be booting or offline; handled in Settings page
    }
  }, []);

  useEffect(() => {
    refreshIntegrations();
  }, [refreshIntegrations]);

  // Persist active analysis context safely (no secrets, bounded size)
  useEffect(() => {
    saveStoredSession({
      repoUrl,
      selectedFile,
      analysis,
      contributions,
      bugReport,
      chatMessages,
    });
  }, [repoUrl, selectedFile, analysis, contributions, bugReport, chatMessages]);

  const analyze = useCallback(
    async (url: string, forceRefresh = false): Promise<AnalyzeRepoResponse | null> => {
      const trimmed = url.trim();
      if (!trimmed) {
        setError('Enter a public GitHub repository URL to analyze.');
        return null;
      }
      setAnalyzing(true);
      setError(null);
      try {
        const result = await api.analyzeRepo(trimmed, forceRefresh);
        const isDifferentRepo = analysis?.metadata.repo_key !== result.metadata.repo_key;
        setAnalysis(result);
        setRepoUrl(result.metadata.url);
        localStorage.setItem(LAST_URL_KEY, result.metadata.url);

        if (isDifferentRepo) {
          setContributions(null);
          setBugReport(null);
          setChatMessages([]);
          const defaultFile =
            result.architecture.entry_points[0] ||
            result.tree.find((n) => n.type === 'blob' && n.name.toLowerCase() !== 'package-lock.json')?.path ||
            null;
          setSelectedFile(defaultFile);
        }

        setRecentRepos((prev) => {
          const next = [result.metadata.url, ...prev.filter((u) => u.toLowerCase() !== result.metadata.url.toLowerCase())].slice(0, 6);
          localStorage.setItem(RECENT_KEY, JSON.stringify(next));
          return next;
        });
        return result;
      } catch (err) {
        const msg = err instanceof Error ? err.message : 'Failed to analyze repository.';
        setError(msg);
        return null;
      } finally {
        setAnalyzing(false);
      }
    },
    [analysis?.metadata.repo_key]
  );

  const clearError = useCallback(() => setError(null), []);

  return (
    <RepoContext.Provider
      value={{
        repoUrl,
        analysis,
        analyzing,
        error,
        selectedFile,
        setSelectedFile,
        recentRepos,
        integrations,
        contributions,
        setContributions,
        bugReport,
        setBugReport,
        chatMessages,
        setChatMessages,
        analyze,
        clearError,
        refreshIntegrations,
      }}
    >
      {children}
    </RepoContext.Provider>
  );
}

export function useRepo() {
  const ctx = useContext(RepoContext);
  if (!ctx) {
    throw new Error('useRepo must be used inside RepoProvider');
  }
  return ctx;
}
