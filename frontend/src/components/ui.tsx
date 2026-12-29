import React from 'react';
import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  Info,
  Loader2,
  ShieldAlert,
  Sparkles,
  X,
} from 'lucide-react';
import type { SeverityLevel, VerificationStatus } from '../types';

export function formatNumber(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return String(n);
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return 'Unknown';
  try {
    const d = new Date(iso);
    return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
  } catch {
    return iso;
  }
}

export function Card({
  children,
  className = '',
}: {
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={`rounded-lg border border-[#30363d] bg-[#161b22] ${className}`}>
      {children}
    </div>
  );
}

export function CardHeader({
  title,
  subtitle,
  action,
}: {
  title: React.ReactNode;
  subtitle?: React.ReactNode;
  action?: React.ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#30363d] px-4 py-3">
      <div>
        <h3 className="text-sm font-semibold text-[#e6edf3]">{title}</h3>
        {subtitle && <p className="mt-0.5 text-xs text-[#8b949e]">{subtitle}</p>}
      </div>
      {action}
    </div>
  );
}

export function Badge({
  children,
  tone = 'default',
  className = '',
}: {
  children: React.ReactNode;
  tone?: 'default' | 'accent' | 'success' | 'warning' | 'danger';
  className?: string;
}) {
  const styles: Record<string, string> = {
    default: 'border-[#30363d] bg-[#21262d] text-[#c9d1d9]',
    accent: 'border-[#58a6ff]/40 bg-[#58a6ff]/10 text-[#58a6ff]',
    success: 'border-[#3fb950]/40 bg-[#3fb950]/10 text-[#3fb950]',
    warning: 'border-[#d29922]/40 bg-[#d29922]/10 text-[#e3b341]',
    danger: 'border-[#f85149]/40 bg-[#f85149]/10 text-[#ff7b72]',
  };
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium ${styles[tone]} ${className}`}
    >
      {children}
    </span>
  );
}

export function VerificationBadge({ status }: { status: VerificationStatus }) {
  if (status === 'verified_static') {
    return (
      <Badge tone="success">
        <CheckCircle2 className="h-3 w-3" />
        Verified static
      </Badge>
    );
  }
  if (status === 'ai_suggestion') {
    return (
      <Badge tone="accent">
        <Sparkles className="h-3 w-3" />
        AI suggestion
      </Badge>
    );
  }
  return (
    <Badge tone="warning">
      <Info className="h-3 w-3" />
      Heuristic suggestion
    </Badge>
  );
}

export function SeverityBadge({ severity }: { severity: SeverityLevel }) {
  if (severity === 'high') {
    return (
      <Badge tone="danger">
        <ShieldAlert className="h-3 w-3" />
        High
      </Badge>
    );
  }
  if (severity === 'medium') {
    return (
      <Badge tone="warning">
        <AlertTriangle className="h-3 w-3" />
        Medium
      </Badge>
    );
  }
  if (severity === 'low') {
    return <Badge tone="accent">Low</Badge>;
  }
  return <Badge tone="default">Info</Badge>;
}

export function ErrorBanner({
  message,
  onDismiss,
}: {
  message: string;
  onDismiss?: () => void;
}) {
  return (
    <div
      role="alert"
      className="flex items-start gap-2.5 rounded-lg border border-[#f85149]/40 bg-[#f85149]/10 px-4 py-3 text-sm text-[#ff7b72]"
    >
      <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
      <div className="flex-1">{message}</div>
      {onDismiss && (
        <button
          onClick={onDismiss}
          className="rounded p-0.5 text-[#ff7b72]/80 hover:bg-[#f85149]/20 hover:text-[#ff7b72]"
          aria-label="Dismiss error"
        >
          <X className="h-4 w-4" />
        </button>
      )}
    </div>
  );
}

export function LoadingBlock({ label = 'Loading…' }: { label?: string }) {
  return (
    <div className="flex flex-col items-center justify-center rounded-lg border border-[#30363d] bg-[#161b22] px-6 py-12 text-center">
      <Loader2 className="h-6 w-6 animate-spin text-[#58a6ff]" />
      <p className="mt-3 text-sm text-[#8b949e]">{label}</p>
    </div>
  );
}

export function EmptyState({
  icon,
  title,
  description,
  action,
}: {
  icon: React.ReactNode;
  title: string;
  description: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center rounded-lg border border-dashed border-[#30363d] bg-[#161b22]/60 px-6 py-14 text-center">
      <div className="flex h-11 w-11 items-center justify-center rounded-lg border border-[#30363d] bg-[#0d1117] text-[#8b949e]">
        {icon}
      </div>
      <h3 className="mt-4 text-base font-semibold text-[#e6edf3]">{title}</h3>
      <p className="mt-1.5 max-w-md text-sm text-[#8b949e]">{description}</p>
      {action && <div className="mt-5">{action}</div>}
    </div>
  );
}

export function Button({
  children,
  variant = 'secondary',
  size = 'md',
  className = '',
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: 'primary' | 'secondary' | 'ghost' | 'danger';
  size?: 'sm' | 'md' | 'lg';
}) {
  const variants = {
    primary: 'bg-[#238636] text-white border-[#3fb950]/40 hover:bg-[#2ea043] disabled:opacity-50',
    secondary: 'bg-[#21262d] text-[#c9d1d9] border-[#30363d] hover:bg-[#30363d] hover:text-[#e6edf3] disabled:opacity-50',
    ghost: 'bg-transparent text-[#8b949e] border-transparent hover:bg-[#21262d] hover:text-[#e6edf3] disabled:opacity-50',
    danger: 'bg-[#f85149]/15 text-[#ff7b72] border-[#f85149]/40 hover:bg-[#f85149]/25 disabled:opacity-50',
  };
  const sizes = {
    sm: 'px-2.5 py-1.5 text-xs',
    md: 'px-3.5 py-2 text-sm',
    lg: 'px-4 py-2.5 text-sm',
  };
  return (
    <button
      {...props}
      className={`inline-flex items-center justify-center gap-2 rounded-md border font-medium transition-colors focus:outline-none focus:ring-2 focus:ring-[#58a6ff]/50 disabled:cursor-not-allowed ${variants[variant]} ${sizes[size]} ${className}`}
    >
      {children}
    </button>
  );
}
