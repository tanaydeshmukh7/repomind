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

export function RepoProvider({ children }: { children: React.ReactNode }) {
  const [repoUrl, setRepoUrl] = useState<string>(() => localStorage.getItem(LAST_URL_KEY) || '');
  const [analysis, setAnalysis] = useState<AnalyzeRepoResponse | null>(null);
  const [analyzing, setAnalyzing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selectedFile, setSelectedFile] = useState<string | null>(null);
  const [integrations, setIntegrations] = useState<IntegrationStatus | null>(null);
  const [contributions, setContributions] = useState<ContributionsResponse | null>(null);
  const [bugReport, setBugReport] = useState<BugScanResponse | null>(null);
  const [chatMessages, setChatMessages] = useState<ChatTurn[]>([]);
  const [recentRepos, setRecentRepos] = useState<string[]>(() => {
    try {
      const saved = localStorage.getItem(RECENT_KEY);
      return saved ? JSON.parse(saved) : [];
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
