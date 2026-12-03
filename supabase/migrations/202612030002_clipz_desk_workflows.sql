-- Clipz Desk workflow completion: publishing history and content metadata.
-- Apply only to the dedicated staging Supabase project.
alter table public.creator_items
  add column if not exists published_at timestamptz,
  add column if not exists tags text[] not null default '{}';

alter table public.creator_items
  drop constraint if exists creator_items_status;

alter table public.creator_items
  add constraint creator_items_status
  check (status in ('saved','draft','ready','published','archived'));

create index if not exists creator_items_owner_published_idx
  on public.creator_items(user_id, published_at desc)
  where published_at is not null;
