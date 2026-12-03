# AhaTik integration assessment and engineering plan

## Purpose

Build AhaTik as a personal-first social publishing and media workspace that can later support multiple users. Reuse Clipz-stream's proven video-processing capabilities without turning the existing clipper into a tightly coupled monolith.

This document records repository facts inspected on the main branch and the initial safety work on feat/ahatik-platform-foundation. It is an engineering assessment, not a claim that social integrations or the full AhaTik product are already implemented.

## Repository facts verified

- The repository is a mixed project, not a React/Vite website.
- web/index.html and web/app.js implement the current Clipz Studio browser interface using static HTML, CSS and vanilla JavaScript.
- backend/main.py contains a FastAPI service for authentication, video ingestion, clip processing, rendering, job status and downloads.
- backend/modal_app.py defines Modal functions, a shared Modal Volume and an ASGI deployment for the FastAPI service.
- app/ is an Android wrapper. The inspected MainActivity.kt creates a WebView and loads file:///android_asset/index.html; it is not currently a native Jetpack Compose screen, despite Compose plugins/dependencies and the README description.
- The web client currently points directly at a Modal deployment URL and stores its Supabase session in browser localStorage.
- The current clipping flow supports user uploads and URL ingestion. The backend uses yt-dlp, FFmpeg, Groq, Supabase and YouTube transcript retrieval. Platform support must be tested per source; a generic URL input does not prove that every website is supported.
- A recent change removed synthetic fallback clips and added tests ensuring the selector returns only transcript-backed candidates. Preserve this behaviour.

## Existing components worth reusing

| Component | Reuse strategy |
| --- | --- |
| FastAPI processing API | Keep as a media-processing service behind a stable internal API |
| Modal background functions | Reuse for CPU/GPU-intensive clip jobs |
| FFmpeg rendering | Reuse for trimming, aspect-ratio conversion and subtitle burn-in |
| yt-dlp ingestion | Reuse only for supported, permitted public sources; validate source policy and test platform extractors |
| Transcript and clip-selection pipeline | Reuse as the basis for transcription, candidate extraction and clip suggestions |
| Existing web clipper | Keep available as the Clip Studio workspace; do not rewrite it just to add social publishing |
| Android WebView wrapper | Evolve only after deciding whether AhaTik needs a native Android shell, share target and overlay service |

## Target system boundaries

AhaTik should have a central application and separate adapters for external capabilities.

1. AhaTik web application — authenticated workspace, content inbox, composer, calendar, media library, account settings and analytics.
2. AhaTik application API — users, source captures, drafts, publishing orchestration, provider credentials and audit events.
3. Social provider adapters — X and TikTok OAuth/API clients, each implementing only the operations allowed by the provider and the approved application scopes.
4. Media service adapter — calls Clipz-stream for authorized ingestion, transcription, clipping and rendering jobs. The media service returns job IDs and output asset references.
5. AI service — transforms user-provided text, captured post context and available transcripts into drafts. It must label generated material as a draft and must not invent source facts.
6. Capture clients — Chrome extension, Android share target and mobile web/PWA. Capture URL, selected text and user-provided context; do not silently read an entire feed.
7. Publishing worker — schedules, dispatches, retries and records posts. Every public action requires explicit user approval until the user deliberately configures a narrow automation rule.

## Core data model

Use user-scoped records and enforce Row Level Security for every user-owned table.

- social_accounts: provider, provider account ID, display name, granted scopes, token status, encrypted token reference and expiry metadata.
- source_captures: source URL, platform, captured text, title, capture method, permission/rights declaration and timestamps.
- media_assets: storage key, source capture, MIME type, size, duration, dimensions, checksum and processing state.
- transcripts: media asset, language, transcript text, timestamped segments and provenance.
- content_drafts: source references, draft type, target platforms, text, media references, AI model metadata, user edits and approval state.
- publishing_jobs: account, draft, scheduled time, idempotency key, state and retry metadata.
- publishing_attempts: provider response ID, attempt time, outcome and sanitized error details.
- audit_events: account connection, approval, publication and credential lifecycle events.

Never store provider access tokens in browser storage or expose them to the extension UI. Encrypt tokens at rest using a server-side key-management mechanism. Keep service-role keys and provider secrets exclusively in server-side secret storage.

## Required user workflows

### Capture a post or video

1. User invokes the browser extension or Android share action.
2. Capture client submits the current URL and only the selected/visible content that the user explicitly shares.
3. API validates URL scheme and source domain, records the capture and classifies the source.
4. If the source offers an authorized download or the user uploads a file they have rights to use, create a media asset and enqueue processing.
5. If media cannot be lawfully or reliably retrieved, retain the link and provide transcript/context tools only where permitted.

### Generate a reply or post from X

1. Extension captures the selected post text, author handle, URL and any selected thread context.
2. AI returns multiple editable reply/quote-post drafts.
3. User selects and edits a draft.
4. User approves publication to the connected X account.
5. Publishing worker sends the post through the official X API and stores the provider response.

### Repurpose a video

1. User captures a link or uploads a permitted media file.
2. Media service returns transcript and candidate clips with timestamp provenance.
3. AI generates platform-specific captions and original commentary based on the transcript.
4. User reviews the clip, transcript and generated copy.
5. User approves the media and copy for each platform independently.

### Publish to TikTok and X

The composer must not assume both platforms accept identical media or text. Validate each target independently, display unsupported actions clearly, and preserve drafts if a provider rejects a request. TikTok posting and X API access depend on app approval, scopes, account eligibility and provider pricing/limits.

## Media acquisition and rights policy

AhaTik must not promise unrestricted downloads from every website. Use official APIs, platform-provided download/share controls, direct media files that the user is entitled to download, and explicitly supported public sources. Do not bypass private-account controls, DRM, login walls, technical restrictions or access controls. For unsupported sources, save the link and let the user upload an authorized copy.

The existing /api/download endpoint previously accepted an arbitrary external URL and fetched it server-side. That is an SSRF risk. The foundation branch now limits external proxy downloads to the configured Supabase project host, rejects non-public DNS answers, and disables HTTP redirects. The local clip route also rejects path traversal filenames. This is an initial mitigation, not a complete security audit of the ingestion pipeline.

## Initial security and reliability findings

1. Arbitrary URL download proxy: addressed on the foundation branch by host allowlisting, HTTPS enforcement, public-IP DNS checks and disabled redirects.
2. Clip path traversal: the local clip-serving route now rejects non-basename paths.
3. CORS: current backend configuration allows all origins while also enabling credentials. Replace this with explicit environment-specific origins before adding OAuth-connected accounts.
4. URL ingestion: yt-dlp accepts URLs supplied by clients. Before exposing it as a general-purpose capture/download API, add a source policy, SSRF-resistant egress strategy, redirect handling and platform-specific tests.
5. Job authorization: GET /api/jobs/status/{job_id} currently has no visible bearer-token check in the inspected route. Scope jobs to the authenticated owner or use unguessable, short-lived guest capabilities.
6. Upload limits: the browser checks file size, but the server must independently enforce request and file-size limits, MIME validation and processing quotas.
7. Authentication UX: the web client attempts signup after a failed login. Distinguish invalid credentials from an account-not-found response; do not silently convert every login failure into signup.
8. Credential handling: keep OAuth client secrets, provider tokens, AI keys and service-role keys server-side. The Supabase anon key is a public client key, not a substitute for RLS.
9. Operational observability: add structured job IDs, correlation IDs, bounded retries, idempotency, queue visibility, retention rules and sanitized provider errors.

## Delivery sequence

### Foundation
- Isolate work on a feature branch.
- Record and test the existing media-service contract.
- Harden URL proxying, ownership checks, upload limits and CORS.
- Add CI checks for security helpers and backend tests.

### AhaTik core
- Create the AhaTik web application shell and authenticated user workspace.
- Add the content inbox and source capture API.
- Add a Clipz-stream adapter with job lifecycle tracking and durable asset references.
- Add the AI drafting service with editable drafts and a user-approved writing profile.

### Publishing
- Add X OAuth and the smallest required read/write scopes.
- Add TikTok OAuth and Content Posting API integration after app review/approval.
- Add per-platform validation, scheduling, idempotency, retries and publication history.

### Capture clients
- Add Chrome Manifest V3 extension for explicit current-page/selection capture.
- Add Android share-target workflow.
- Evaluate Android overlay only as an optional, user-enabled feature; do not make it a prerequisite for core functionality.

### Hardening and release
- Add integration tests with provider mocks, end-to-end tests, rate limits, audit logs and backup/retention policies.
- Run staging deployments with test accounts.
- Verify each provider capability against its current developer documentation and actual approved scopes.
- Do not change production deployment targets as part of feature-branch development.

## Definition of done

A feature is not complete because its screen renders. It must have:
- a documented API contract;
- server-side validation and authorization;
- persistent state with appropriate RLS;
- observable background-job states and failure handling;
- automated tests for success, failure and permission boundaries;
- staging verification with real provider sandbox/test credentials where available;
- no production deployment or public publishing without explicit approval.
