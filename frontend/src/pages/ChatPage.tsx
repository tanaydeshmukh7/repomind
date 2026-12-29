import React, { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import {
  Bot,
  ExternalLink,
  FileCode2,
  Loader2,
  MessageSquareCode,
  Send,
  Trash2,
  User,
} from 'lucide-react';
import { useRepo } from '../hooks/useRepoContext';
import { api } from '../services/api';
import {
  Badge,
  Button,
  Card,
  EmptyState,
  ErrorBanner,
  VerificationBadge,
} from '../components/ui';

const STARTER_PROMPTS = [
  'Give me an overview of the architecture and where to start reading.',
  'Which files look most important to understand first?',
  'How can I make my first contribution safely?',
  'Are there any potential risks or quality checks tracked on the blackboard?',
];

export function ChatPage() {
  const { analysis, repoUrl, selectedFile, setSelectedFile, chatMessages, setChatMessages } = useRepo();
  const navigate = useNavigate();
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [chatMessages, sending]);

  const sendMessage = async (text: string) => {
    const clean = text.trim();
    if (!analysis || !clean || sending) return;

    const userTurn = {
      id: `u-${Date.now()}`,
      role: 'user' as const,
      content: clean,
      timestamp: new Date().toISOString(),
    };
    const nextHistory = [...chatMessages, userTurn];
    setChatMessages(nextHistory);
    setInput('');
    setSending(true);
    setError(null);

    try {
      const res = await api.chat({
        repo_url: repoUrl || analysis.metadata.url,
        message: clean,
        session_id: analysis.metadata.repo_key,
        history: nextHistory.slice(-8).map((m) => ({ role: m.role, content: m.content })),
        focus_files: selectedFile ? [selectedFile] : [],
      });
      setChatMessages((prev) => [
        ...prev,
        {
          id: `a-${Date.now()}`,
          role: 'assistant',
          content: res.reply,
          sources: res.sources,
          code_example: res.code_example,
          provider: res.provider,
          verification_status: res.verification_status,
          agent_trace: res.agent_trace,
          timestamp: new Date().toISOString(),
        },
      ]);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Chat request failed.');
    } finally {
      setSending(false);
    }
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    sendMessage(input);
  };

  if (!analysis) {
    return (
      <EmptyState
        icon={<MessageSquareCode className="h-5 w-5" />}
        title="Analyze a repository first"
        description="Load a GitHub repository so ResponseSynthesisAgent can ground answers in real source files and the shared blackboard."
        action={
          <Button variant="primary" onClick={() => navigate('/dashboard')}>
            Go to Overview
          </Button>
        }
      />
    );
  }

  return (
    <div className="flex h-[calc(100vh-8.5rem)] min-h-[540px] flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-lg font-semibold text-[#e6edf3]">AI Repository Chat</h1>
          <p className="text-xs text-[#8b949e]">
            Grounded in fetched files from <code className="font-mono text-[#58a6ff]">{analysis.metadata.full_name}</code>
            {selectedFile ? (
              <>
                {' '}· Focus: <code className="font-mono text-[#c9d1d9]">{selectedFile}</code>
              </>
            ) : null}
          </p>
        </div>
        {chatMessages.length > 0 && (
          <Button variant="ghost" size="sm" onClick={() => setChatMessages([])}>
            <Trash2 className="h-3.5 w-3.5" />
            Clear chat
          </Button>
        )}
      </div>

      {error && <ErrorBanner message={error} onDismiss={() => setError(null)} />}

      <Card className="flex flex-1 flex-col overflow-hidden">
        <div className="flex-1 space-y-4 overflow-y-auto p-4">
          {chatMessages.length === 0 ? (
            <div className="flex h-full flex-col items-center justify-center text-center">
              <div className="flex h-11 w-11 items-center justify-center rounded-lg border border-[#30363d] bg-[#0d1117] text-[#58a6ff]">
                <Bot className="h-5 w-5" />
              </div>
              <h3 className="mt-3 text-sm font-semibold text-[#e6edf3]">
                Ask anything about {analysis.metadata.name}
              </h3>
              <p className="mt-1 max-w-md text-xs text-[#8b949e]">
                RepoMind retrieves matching files directly from GitHub and combines them with the persistent Swarm Blackboard state.
              </p>
              <div className="mt-5 grid w-full max-w-2xl grid-cols-1 gap-2 sm:grid-cols-2">
                {STARTER_PROMPTS.map((prompt) => (
                  <button
                    key={prompt}
                    type="button"
                    onClick={() => sendMessage(prompt)}
                    className="rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-2.5 text-left text-xs text-[#c9d1d9] transition-colors hover:border-[#58a6ff] hover:text-[#e6edf3]"
                  >
                    {prompt}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            chatMessages.map((msg) => (
              <div
                key={msg.id}
                className={`flex gap-3 ${msg.role === 'user' ? 'justify-end' : 'justify-start'}`}
              >
                {msg.role === 'assistant' && (
                  <div className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-[#30363d] bg-[#0d1117] text-[#58a6ff]">
                    <Bot className="h-4 w-4" />
                  </div>
                )}
                <div
                  className={`max-w-3xl rounded-lg border px-4 py-3 text-sm ${
                    msg.role === 'user'
                      ? 'border-[#58a6ff]/40 bg-[#58a6ff]/10 text-[#e6edf3]'
                      : 'border-[#30363d] bg-[#0d1117] text-[#e6edf3]'
                  }`}
                >
                  {msg.role === 'user' ? (
                    <p className="whitespace-pre-wrap text-xs sm:text-sm">{msg.content}</p>
                  ) : (
                    <div className="space-y-3">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge tone="default">Engine: {msg.provider || 'local'}</Badge>
                        {msg.verification_status && (
                          <VerificationBadge status={msg.verification_status} />
                        )}
                      </div>
                      <div className="rm-prose text-xs sm:text-sm">
                        <ReactMarkdown remarkPlugins={[remarkGfm]}>{msg.content}</ReactMarkdown>
                      </div>
                      {msg.code_example && (
                        <div>
                          <div className="mb-1 text-[11px] font-medium text-[#8b949e]">
                            Relevant source excerpt
                          </div>
                          <pre className="overflow-x-auto rounded-md border border-[#30363d] bg-[#161b22] p-3 font-mono text-[11px] leading-5 text-[#c9d1d9]">
                            <code>{msg.code_example}</code>
                          </pre>
                        </div>
                      )}
                      {msg.sources && msg.sources.length > 0 && (
                        <div className="border-t border-[#21262d] pt-2.5">
                          <div className="mb-1.5 text-[11px] font-semibold uppercase tracking-wider text-[#6e7681]">
                            Source references
                          </div>
                          <div className="flex flex-wrap gap-1.5">
                            {msg.sources.map((src) => (
                              <div
                                key={src.file_path}
                                className="inline-flex items-center gap-1 rounded border border-[#30363d] bg-[#161b22] px-2 py-1 text-[11px]"
                              >
                                <button
                                  type="button"
                                  onClick={() => {
                                    setSelectedFile(src.file_path);
                                    navigate('/explorer');
                                  }}
                                  className="inline-flex items-center gap-1 font-mono text-[#58a6ff] hover:underline"
                                >
                                  <FileCode2 className="h-3 w-3" />
                                  {src.file_path}
                                </button>
                                {src.html_url && (
                                  <a
                                    href={src.html_url}
                                    target="_blank"
                                    rel="noreferrer"
                                    className="text-[#6e7681] hover:text-[#e6edf3]"
                                    aria-label={`Open ${src.file_path} on GitHub`}
                                  >
                                    <ExternalLink className="h-3 w-3" />
                                  </a>
                                )}
                              </div>
                            ))}
                          </div>
                        </div>
                      )}
                      {msg.agent_trace && msg.agent_trace.length > 0 && (
                        <details className="text-[11px] text-[#6e7681]">
                          <summary className="cursor-pointer hover:text-[#8b949e]">
                            Agent swarm trace ({msg.agent_trace.length} steps)
                          </summary>
                          <ul className="mt-1.5 space-y-1 pl-4 font-mono">
                            {msg.agent_trace.map((t, i) => (
                              <li key={i}>{t}</li>
                            ))}
                          </ul>
                        </details>
                      )}
                    </div>
                  )}
                </div>
                {msg.role === 'user' && (
                  <div className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-[#30363d] bg-[#21262d] text-[#c9d1d9]">
                    <User className="h-4 w-4" />
                  </div>
                )}
              </div>
            ))
          )}
          {sending && (
            <div className="flex items-center gap-2 text-xs text-[#8b949e]">
              <Loader2 className="h-4 w-4 animate-spin text-[#58a6ff]" />
              Fetching matching files and synthesizing response…
            </div>
          )}
          <div ref={bottomRef} />
        </div>

        <form onSubmit={handleSubmit} className="border-t border-[#30363d] bg-[#161b22] p-3">
          <div className="flex items-center gap-2">
            <input
              type="text"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder={`Ask a question about ${analysis.metadata.full_name}…`}
              className="flex-1 rounded-md border border-[#30363d] bg-[#0d1117] px-3 py-2 text-sm text-[#e6edf3] placeholder-[#6e7681] focus:border-[#58a6ff] focus:outline-none"
            />
            <Button type="submit" variant="primary" disabled={sending || !input.trim()}>
              <Send className="h-3.5 w-3.5" />
              Send
            </Button>
          </div>
        </form>
      </Card>
    </div>
  );
}
