import { useState } from 'react';
import {
  ArrowRight,
  Bot,
  Box,
  Database,
  FileCode2,
  FileText,
  FolderGit2,
  Layout,
  Server,
  Settings2,
  TestTube2,
} from 'lucide-react';
import type { ArchitectureNode, ArchitectureSummary } from '../types';
import { Badge } from './ui';

const LAYER_META: Record<
  ArchitectureNode['layer'],
  { label: string; color: string; icon: React.ComponentType<{ className?: string }> }
> = {
  entry: { label: 'Entry', color: 'text-[#e6edf3] border-[#30363d]', icon: FolderGit2 },
  frontend: { label: 'Frontend', color: 'text-[#58a6ff] border-[#58a6ff]/40', icon: Layout },
  backend: { label: 'Backend', color: 'text-[#3fb950] border-[#3fb950]/40', icon: Server },
  agents: { label: 'AI / Agents', color: 'text-[#d2a8ff] border-[#d2a8ff]/40', icon: Bot },
  data: { label: 'Data / State', color: 'text-[#e3b341] border-[#d29922]/40', icon: Database },
  config: { label: 'CI / Config', color: 'text-[#8b949e] border-[#30363d]', icon: Settings2 },
  tests: { label: 'Tests', color: 'text-[#79c0ff] border-[#58a6ff]/30', icon: TestTube2 },
  docs: { label: 'Docs', color: 'text-[#8b949e] border-[#30363d]', icon: FileText },
  other: { label: 'Module', color: 'text-[#8b949e] border-[#30363d]', icon: Box },
};

export function ArchitectureGraph({
  architecture,
  onSelectFile,
}: {
  architecture: ArchitectureSummary;
  onSelectFile?: (path: string) => void;
}) {
  const [activeId, setActiveId] = useState<string | null>(architecture.nodes[0]?.id || null);
  const activeNode = architecture.nodes.find((n) => n.id === activeId) || architecture.nodes[0];

  const getNodeLabel = (id: string) => architecture.nodes.find((n) => n.id === id)?.label || id;

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {architecture.nodes.map((node) => {
          const meta = LAYER_META[node.layer] || LAYER_META.other;
          const Icon = meta.icon;
          const selected = activeNode?.id === node.id;
          return (
            <button
              key={node.id}
              type="button"
              onClick={() => setActiveId(node.id)}
              className={`flex flex-col rounded-lg border p-3.5 text-left transition-colors ${
                selected
                  ? 'border-[#58a6ff] bg-[#1c2128]'
                  : 'border-[#30363d] bg-[#0d1117] hover:border-[#484f58] hover:bg-[#161b22]'
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span
                    className={`flex h-7 w-7 items-center justify-center rounded-md border bg-[#161b22] ${meta.color}`}
                  >
                    <Icon className="h-3.5 w-3.5" />
                  </span>
                  <span className="truncate font-mono text-xs font-medium text-[#e6edf3]">
                    {node.label}
                  </span>
                </div>
                <Badge tone="default">{node.file_count} files</Badge>
              </div>
              <p className="mt-2 line-clamp-2 text-xs text-[#8b949e]">{node.description}</p>
              <div className="mt-2.5 flex items-center gap-2 text-[11px] text-[#6e7681]">
                <span className="uppercase tracking-wider">{meta.label}</span>
              </div>
            </button>
          );
        })}
      </div>

      {/* Edge flow list */}
      {architecture.edges.length > 0 && (
        <div className="rounded-lg border border-[#30363d] bg-[#0d1117] p-3.5">
          <div className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-[#8b949e]">
            Inferred module relationships
          </div>
          <div className="flex flex-wrap gap-2">
            {architecture.edges.map((edge, idx) => (
              <div
                key={`${edge.source}-${edge.target}-${idx}`}
                className="inline-flex items-center gap-1.5 rounded-md border border-[#30363d] bg-[#161b22] px-2.5 py-1 text-xs"
              >
                <span className="font-mono text-[#e6edf3]">{getNodeLabel(edge.source)}</span>
                <ArrowRight className="h-3 w-3 text-[#58a6ff]" />
                <span className="font-mono text-[#e6edf3]">{getNodeLabel(edge.target)}</span>
                <span className="text-[#8b949e]">({edge.label})</span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Selected node details */}
      {activeNode && activeNode.sample_files.length > 0 && (
        <div className="rounded-lg border border-[#30363d] bg-[#0d1117] p-3.5">
          <div className="mb-2 flex items-center justify-between gap-2">
            <span className="text-xs font-medium text-[#e6edf3]">
              Sample files in <code className="font-mono text-[#58a6ff]">{activeNode.label}</code>
            </span>
            <span className="text-[11px] text-[#8b949e]">Click to inspect</span>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {activeNode.sample_files.map((fp) => (
              <button
                key={fp}
                type="button"
                onClick={() => onSelectFile?.(fp)}
                className="inline-flex items-center gap-1.5 rounded-md border border-[#30363d] bg-[#161b22] px-2.5 py-1 font-mono text-xs text-[#c9d1d9] transition-colors hover:border-[#58a6ff] hover:text-[#58a6ff]"
              >
                <FileCode2 className="h-3 w-3 shrink-0" />
                {fp}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
