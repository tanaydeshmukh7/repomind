-- Optional Supabase schema for persistent RepoMind state & Stateful Swarm blackboards.
-- Run this in your Supabase SQL Editor when enabling SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY.

create table if not exists public.repositories (
    repo_key text primary key,
    owner text not null,
    name text not null,
    url text not null,
    default_branch text not null default 'main',
    metadata jsonb not null default '{}'::jsonb,
    readme text not null default '',
    updated_at timestamptz not null default now()
);

create table if not exists public.swarm_blackboards (
    repo_key text primary key,
    state_json jsonb not null,
    iteration integer not null default 0,
    updated_at timestamptz not null default now()
);

create table if not exists public.chat_messages (
    id uuid primary key default gen_random_uuid(),
    repo_key text not null,
    session_id text not null,
    role text not null check (role in ('user', 'assistant', 'system')),
    content text not null,
    sources jsonb not null default '[]'::jsonb,
    provider text not null default 'local',
    created_at timestamptz not null default now()
);

create index if not exists idx_chat_messages_repo_session
    on public.chat_messages (repo_key, session_id, created_at);
