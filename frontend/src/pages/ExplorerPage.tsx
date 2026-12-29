import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Bug,
  ChevronDown,
  ChevronRight,
  ExternalLink,
  FileCode2,
  Folder,
  FolderOpen,
  FolderTree,
  Search,
  Sparkles,
} from 'lucide-react';
import { useRepo } from '../hooks/useRepoContext';
import { api } from '../services/api';
import type { FileContentResponse, TreeNode } from '../types';
import { Badge, Button, Card, EmptyState, ErrorBanner, LoadingBlock, formatBytes } from '../components/ui';

interface FolderGroup {
  name: string;
  path: string;
  type: 'blob' | 'tree';
  children: FolderGroup[];
  size: number | null;
}

function buildHierarchy(nodes: TreeNode[]): FolderGroup[] {
  const root: FolderGroup = { name: '', path: '', type: 'tree', children: [], size: null };
  const map = new Map<string, FolderGroup>([['', root]]);

  for (const node of nodes) {
    const parts = node.path.split('/');
    let parentPath = '';
    for (let i = 0; i < parts.length; i++) {
      const part = parts[i];
      const currentPath = parentPath ? `${parentPath}/${part}` : part;
      const isLast = i === parts.length - 1;
      if (!map.has(currentPath)) {
        const entry: FolderGroup = {
          name: part,
          path: currentPath,
          type: isLast ? node.type : 'tree',
          children: [],
          size: isLast ? node.size : null,
        };
        map.set(currentPath, entry);
        map.get(parentPath)?.children.push(entry);
      }
      parentPath = currentPath;
    }
  }

  const sortNodes = (list: FolderGroup[]) => {
    list.sort((a, b) => {
      if (a.type !== b.type) return a.type === 'tree' ? -1 : 1;
      return a.name.localeCompare(b.name);
    });
    for (const item of list) {
      if (item.children.length) sortNodes(item.children);
    }
  };
  sortNodes(root.children);
  return root.children;
}

function FileTreeItem({
  item,
  depth,
  selectedFile,
  expanded,
  toggleDir,
  onSelect,
}: {
  item: FolderGroup;
  depth: number;
  selectedFile: string | null;
  expanded: Set<string>;
  toggleDir: (path: string) => void;
  onSelect: (path: string) => void;
}) {
  const isDir = item.type === 'tree';
  const isOpen = expanded.has(item.path);
  const isSelected = selectedFile === item.path;

  return (
    <div>
      <button
        type="button"
        onClick={() => (isDir ? toggleDir(item.path) : onSelect(item.path))}
        className={`flex w-full items-center gap-1.5 rounded px-2 py-1 text-left text-xs transition-colors ${
          isSelected
            ? 'bg-[#21262d] text-[#58a6ff]'
            : 'text-[#c9d1d9] hover:bg-[#1c2128]'
        }`}
        style={{ paddingLeft: `${depth * 14 + 8}px` }}
      >
        {isDir ? (
          <>
            {isOpen ? (
              <ChevronDown className="h-3.5 w-3.5 shrink-0 text-[#6e7681]" />
            ) : (
              <ChevronRight className="h-3.5 w-3.5 shrink-0 text-[#6e7681]" />
            )}
            {isOpen ? (
              <FolderOpen className="h-3.5 w-3.5 shrink-0 text-[#58a6ff]" />
            ) : (
              <Folder className="h-3.5 w-3.5 shrink-0 text-[#58a6ff]" />
            )}
          </>
        ) : (
          <>
            <span className="w-3.5 shrink-0" />
            <FileCode2 className="h-3.5 w-3.5 shrink-0 text-[#8b949e]" />
          </>
        )}
        <span className="truncate font-mono">{item.name}</span>
      </button>
      {isDir && isOpen && (
        <div>
          {item.children.map((child) => (
            <FileTreeItem
              key={child.path}
              item={child}
              depth={depth + 1}
              selectedFile={selectedFile}
              expanded={expanded}
              toggleDir={toggleDir}
              onSelect={onSelect}
            />
          ))}
        </div>
      )}
    </div>
  );
}

export function ExplorerPage() {
  const { analysis, repoUrl, selectedFile, setSelectedFile } = useRepo();
  const navigate = useNavigate();
  const [filter, setFilter] = useState('');
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const [fileData, setFileData] = useState<FileContentResponse | null>(null);
  const [loadingFile, setLoadingFile] = useState(false);
  const [fileError, setFileError] = useState<string | null>(null);

  const hierarchy = useMemo(() => {
    if (!analysis) return [];
    const nodes = filter.trim()
      ? analysis.tree.filter((n) => n.type === 'blob' && n.path.toLowerCase().includes(filter.toLowerCase()))
      : analysis.tree;
    return buildHierarchy(nodes);
  }, [analysis, filter]);

  useEffect(() => {
    if (!analysis || !selectedFile) return;
    let active = true;
    setLoadingFile(true);
    setFileError(null);
    setFileData(null);
    api
      .getFile(repoUrl || analysis.metadata.url, selectedFile)
      .then((res) => {
        if (active) setFileData(res);
      })
      .catch((err) => {
        if (active) setFileError(err instanceof Error ? err.message : 'Failed to load file.');
      })
      .finally(() => {
        if (active) setLoadingFile(false);
      });
    return () => {
      active = false;
    };
  }, [analysis, repoUrl, selectedFile]);

  if (!analysis) {
    return (
      <EmptyState
        icon={<FolderTree className="h-5 w-5" />}
        title="Analyze a repository first"
        description="Once a repository is loaded, you can browse its folders, inspect source files, and launch AI explanations or bug scans."
        action={
          <Button variant="primary" onClick={() => navigate('/dashboard')}>
            Go to Overview
          </Button>
        }
      />
    );
  }

  const toggleDir = (path: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  };

  const lines = fileData ? fileData.content.split('\n') : [];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-[#e6edf3]">File Explorer</h1>
          <p className="text-xs text-[#8b949e]">
            {analysis.stats.total_files} files across {analysis.stats.total_directories} folders
            {analysis.tree_truncated ? ' (tree truncated by GitHub API limit)' : ''}
          </p>
        </div>
      </div>

      <div className="grid min-w-0 grid-cols-1 gap-4 lg:grid-cols-12">
        {/* Tree sidebar */}
        <Card className="flex h-[520px] min-w-0 flex-col lg:col-span-4 lg:h-[680px] xl:col-span-3">
          <div className="border-b border-[#30363d] p-2.5">
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#6e7681]" />
              <input
                type="text"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
                placeholder="Filter files…"
                className="w-full rounded-md border border-[#30363d] bg-[#0d1117] py-1.5 pl-8 pr-2.5 text-xs text-[#e6edf3] placeholder-[#6e7681] focus:border-[#58a6ff] focus:outline-none"
              />
            </div>
          </div>
          <div className="flex-1 overflow-y-auto p-1.5">
            {filter.trim() ? (
              analysis.tree
                .filter((n) => n.type === 'blob' && n.path.toLowerCase().includes(filter.toLowerCase()))
                .slice(0, 150)
                .map((n) => (
                  <button
                    key={n.path}
                    type="button"
                    onClick={() => setSelectedFile(n.path)}
                    className={`flex w-full items-center gap-1.5 rounded px-2 py-1 text-left font-mono text-xs ${
                      selectedFile === n.path
                        ? 'bg-[#21262d] text-[#58a6ff]'
                        : 'text-[#c9d1d9] hover:bg-[#1c2128]'
                    }`}
                  >
                    <FileCode2 className="h-3.5 w-3.5 shrink-0 text-[#8b949e]" />
                    <span className="truncate">{n.path}</span>
                  </button>
                ))
            ) : (
              hierarchy.map((item) => (
                <FileTreeItem
                  key={item.path}
                  item={item}
                  depth={0}
                  selectedFile={selectedFile}
                  expanded={expanded}
                  toggleDir={toggleDir}
                  onSelect={(p) => setSelectedFile(p)}
                />
              ))
            )}
          </div>
        </Card>

        {/* Code viewer */}
        <Card className="flex h-[600px] min-w-0 flex-col overflow-hidden lg:col-span-8 lg:h-[680px] xl:col-span-9">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#30363d] bg-[#161b22] px-4 py-2.5">
            <div className="min-w-0">
              <div className="truncate font-mono text-xs font-medium text-[#e6edf3]">
                {selectedFile || 'Select a file to preview'}
              </div>
              {fileData && (
                <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px] text-[#8b949e]">
                  <span>{fileData.language}</span>
                  <span>·</span>
                  <span>{fileData.lines} lines</span>
                  <span>·</span>
                  <span>{formatBytes(fileData.size)}</span>
                  <span>·</span>
                  <span className="font-mono">sha {fileData.sha.slice(0, 7)}</span>
                </div>
              )}
            </div>
            {fileData && (
              <div className="flex flex-wrap items-center gap-1.5">
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => navigate('/explain')}
                >
                  <Sparkles className="h-3.5 w-3.5 text-[#58a6ff]" />
                  Explain
                </Button>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => navigate('/bugs')}
                >
                  <Bug className="h-3.5 w-3.5 text-[#e3b341]" />
                  Scan Bugs
                </Button>
                {fileData.html_url && (
                  <a
                    href={fileData.html_url}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 rounded-md border border-[#30363d] bg-[#21262d] px-2 py-1.5 text-xs text-[#c9d1d9] hover:border-[#58a6ff]"
                  >
                    <ExternalLink className="h-3.5 w-3.5" />
                  </a>
                )}
              </div>
            )}
          </div>

          {fileData && fileData.functions.length > 0 && (
            <div className="flex items-center gap-1.5 overflow-x-auto border-b border-[#21262d] bg-[#0d1117] px-4 py-1.5 text-[11px]">
              <span className="shrink-0 text-[#6e7681]">Symbols:</span>
              {fileData.functions.slice(0, 12).map((fn) => (
                <Badge key={fn} tone="default" className="shrink-0 font-mono">
                  {fn}
                </Badge>
              ))}
            </div>
          )}

          <div className="flex-1 overflow-auto bg-[#0d1117]">
            {loadingFile ? (
              <div className="p-6">
                <LoadingBlock label={`Fetching ${selectedFile} from GitHub…`} />
              </div>
            ) : fileError ? (
              <div className="p-4">
                <ErrorBanner message={fileError} />
              </div>
            ) : !fileData ? (
              <div className="flex h-full items-center justify-center p-6 text-sm text-[#8b949e]">
                Choose a file from the repository tree to inspect its contents.
              </div>
            ) : (
              <table className="w-full border-collapse font-mono text-xs leading-5">
                <tbody>
                  {lines.map((line, i) => (
                    <tr key={i} className="hover:bg-[#161b22]/70">
                      <td className="select-none border-r border-[#21262d] px-3 py-0.5 text-right text-[#6e7681]">
                        {i + 1}
                      </td>
                      <td className="whitespace-pre px-4 py-0.5 text-[#e6edf3]">
                        {line || ' '}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </Card>
      </div>
    </div>
  );
}
