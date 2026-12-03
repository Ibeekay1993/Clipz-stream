# Clipz Desk — staging setup

Clipz Desk is a personal creator workspace added alongside the existing Clipz Studio. It is not a replacement for the video editor or processing backend.

## Product rules

- Personal account only for the first release.
- Manual publishing only: drafts, copy/export, platform hand-off and planning reminders. No background social posting.
- No X or TikTok API keys are required for this initial scope.
- Use platform logos/names only as destination labels; do not present this product as affiliated with those platforms.
- The AhaTik application was a workflow reference only. Its name, logo, wording and visual identity are not part of Clipz Desk.

## Run locally

1. Create a **separate staging Supabase project**. Do not point this workspace at a production project or reuse the Clipz Studio production database.
2. In Supabase SQL Editor, apply `supabase/migrations/202612030001_clipz_desk.sql`.
3. Copy `workspace/config.example.js` to `workspace/config.js`; set the staging project URL and its public anon key. The config file is git-ignored.
4. Serve the repository root with a local static server (for example `python -m http.server 4173`) and open `/workspace/`.
5. Register your own test account. If Supabase email confirmation is enabled, confirm the email before signing in.

The anon key is designed to be public. Never place a Supabase service-role key, database password, or AI provider secret in `config.js`, extension files or browser code.

## Implemented in the current repository

- Supabase email/password sign-up and sign-in.
- Owner-scoped source captures and drafts using RLS.
- AI content generation through authenticated POST /api/creator/generate; provider keys remain server-side.
- AI tasks: posts, captions, replies, quote posts, threads, summaries and repurposing.
- Existing Clipz video processing submission from Media Studio, with authenticated job-status polling and clip previews.
- Job-status ownership checks for account-owned processing jobs.
- Manual publishing history: mark a ready draft as published; no social account posting occurs.
- PWA share target for receiving shared text and URLs on supported Android browsers.
- Existing Clipz Studio link and processing pipeline remain in place.

## Required staging configuration

- Apply both SQL migrations in order.
- Set SUPABASE_URL and SUPABASE_KEY on the staging backend.
- Set GROQ_API_KEY in the staging backend secret manager. Optionally set CLIPZ_WRITING_MODEL.
- Deploy the updated FastAPI backend to a separate staging service and put that URL in workspace/config.js.
- Configure workspace/config.js with the staging Supabase URL and public anon key.
- Keep AI provider keys, Supabase service-role keys and database passwords out of browser code.

## Still outstanding

- Connect processed clips to a durable Clipz Desk media-library table and storage bucket.
- Add upload support, file-size/type validation and retention controls to the Desk workflow.
- Add transcript retrieval and media metadata synchronisation.
- Improve inbox search, tags, collections and duplicate detection.
- Expand the planner into a calendar view with reminder notifications.
- Complete extension capture confirmation and test supported sites.
- Add full automated backend/frontend tests, security review and end-to-end staging verification.
- Review the existing backend download proxy for SSRF controls and audit tracked cookie/build artifacts.

Do not expose this workspace publicly until the security items above are completed and tested. Existing Clipz Studio has its own backend and security findings; this new workspace migration does not fix those unrelated issues.
