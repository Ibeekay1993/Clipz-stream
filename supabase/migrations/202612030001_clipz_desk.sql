-- Clipz Desk: personal creator workspace.
-- Apply only to the dedicated STAGING Supabase project before opening workspace/.
create extension if not exists pgcrypto;

create table if not exists public.creator_items (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  kind text not null check (kind in ('capture','draft')),
  source_url text,
  platform text not null default 'General',
  title text not null default '',
  body text not null default '',
  draft_type text,
  status text not null default 'saved',
  scheduled_for timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint creator_items_kind_fields check (
    (kind = 'capture' and source_url is not null and draft_type is null)
    or (kind = 'draft' and source_url is null and draft_type is not null)
  ),
  constraint creator_items_status check (
    status in ('saved','draft','ready','archived')
  )
);

create index if not exists creator_items_owner_created_idx
  on public.creator_items(user_id, created_at desc);
create index if not exists creator_items_owner_schedule_idx
  on public.creator_items(user_id, scheduled_for)
  where scheduled_for is not null;

alter table public.creator_items enable row level security;
alter table public.creator_items force row level security;

drop policy if exists "creator items select own" on public.creator_items;
create policy "creator items select own"
  on public.creator_items for select to authenticated
  using (auth.uid() = user_id);

drop policy if exists "creator items insert own" on public.creator_items;
create policy "creator items insert own"
  on public.creator_items for insert to authenticated
  with check (auth.uid() = user_id);

drop policy if exists "creator items update own" on public.creator_items;
create policy "creator items update own"
  on public.creator_items for update to authenticated
  using (auth.uid() = user_id)
  with check (auth.uid() = user_id);

drop policy if exists "creator items delete own" on public.creator_items;
create policy "creator items delete own"
  on public.creator_items for delete to authenticated
  using (auth.uid() = user_id);

grant select, insert, update, delete on public.creator_items to authenticated;

create or replace function public.set_creator_items_updated_at()
returns trigger language plpgsql as $$
begin
  new.updated_at = now();
  return new;
end;
$$;

drop trigger if exists creator_items_updated_at on public.creator_items;
create trigger creator_items_updated_at
  before update on public.creator_items
  for each row execute function public.set_creator_items_updated_at();
