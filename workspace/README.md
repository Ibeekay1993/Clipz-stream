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

## Current implemented slice

- Supabase email/password sign-up and sign-in.
- Owner-scoped persistent source captures and drafts using RLS.
- Capture URL, platform, title and selected text/notes.
- Draft types for standalone posts, captions, replies, quote posts, threads and commentary.
- Copy text, delete items and set manual planning dates.
- Planner explicitly treats dates as reminders, not publishing jobs.
- Link to the existing Clipz Studio interface.

## Not yet implemented / deliberately not simulated

- AI generation: needs a server-side endpoint and an owner-provided AI provider key in staging secret storage. The browser must never receive that secret.
- Clipz media-service job adapter and asset synchronization.
- Chrome extension authenticated capture flow and Android share target.
- Transcript extraction, media download policy and secure upload limits.
- Full E2E suite and staging deployment verification.

Do not expose this workspace publicly until the security items above are completed and tested. Existing Clipz Studio has its own backend and security findings; this new workspace migration does not fix those unrelated issues.
