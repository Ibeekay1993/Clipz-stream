-- Clipz Social Publishing Tables (Native OAuth + Unified Relay APIs)
-- Run once in Supabase SQL Editor: https://supabase.com/dashboard/project/tmfpcjbskawwqjsxeoqs/sql/new

CREATE TABLE IF NOT EXISTS public.clipz_social_connections (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    platform TEXT NOT NULL CHECK (platform IN ('x', 'tiktok', 'youtube', 'instagram', 'linkedin')),
    provider TEXT NOT NULL DEFAULT 'native' CHECK (provider IN ('native', 'ayrshare', 'upload_post')),
    account_id TEXT,
    account_handle TEXT,
    account_name TEXT,
    access_token TEXT NOT NULL,
    refresh_token TEXT,
    token_expires_at TIMESTAMPTZ,
    scopes TEXT,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, platform)
);

CREATE TABLE IF NOT EXISTS public.clipz_publish_jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    platform TEXT NOT NULL CHECK (platform IN ('x', 'tiktok', 'youtube', 'instagram', 'linkedin')),
    provider TEXT NOT NULL CHECK (provider IN ('native', 'ayrshare', 'upload_post')),
    clip_url TEXT NOT NULL,
    title TEXT,
    caption TEXT,
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'uploading', 'published', 'inbox', 'failed')),
    external_post_id TEXT,
    external_post_url TEXT,
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_clipz_social_connections_user ON public.clipz_social_connections(user_id);
CREATE INDEX IF NOT EXISTS idx_clipz_publish_jobs_user_created ON public.clipz_publish_jobs(user_id, created_at DESC);

ALTER TABLE public.clipz_social_connections ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.clipz_publish_jobs ENABLE ROW LEVEL SECURITY;

-- Users can read their own publish history; OAuth tokens are read/written server-side via service role
DROP POLICY IF EXISTS "Users can view own publish jobs" ON public.clipz_publish_jobs;
CREATE POLICY "Users can view own publish jobs"
    ON public.clipz_publish_jobs
    FOR SELECT
    USING (auth.uid() = user_id);

DROP POLICY IF EXISTS "Users can delete own social connections" ON public.clipz_social_connections;
CREATE POLICY "Users can delete own social connections"
    ON public.clipz_social_connections
    FOR DELETE
    USING (auth.uid() = user_id);
