# RecallCam frontend

Next.js App Router, TypeScript, Tailwind CSS 4 and official shadcn/ui components. Read [the UI design system](../DESIGN.md) and [frontend agent instructions](AGENTS.md) before changing the interface.

## Run in Docker

```sh
docker compose up --build -d
docker compose logs -f front
```

Run those commands from the repository root after configuring root `.env` as in the [README](../README.md). Node dependencies live in the frontend image, while source/public directories are mounted for hot reload. Host `node_modules`, `.next` and `front/.env.local` are excluded. The Docker setup does not require host Node.js/npm.

Browser requests default to the same frontend origin. `next.config.mjs` proxies `/api/*` and `/health/live` to the server-only `BACKEND_INTERNAL_URL`, defaulting to `http://backend:8000` in Compose. `BACKEND_PROXY_TIMEOUT_SECONDS` sets the rewrite timeout and `UPLOAD_MAX_BYTES` sets `experimental.proxyClientMaxBodySize` (Next's default 10 MB limit truncates larger uploads). `NEXT_PUBLIC_API_BASE_URL` is an optional direct browser-reachable override; it must never be a Docker-only hostname. Only selected frontend variables enter this container; no backend/model credentials are passed to it.

Open `http://localhost:3000/login`. There is no public sign-up or default account. The first administrator is created through the backend bootstrap command. URLs are configured rather than selected by development operating system. `NEXT_PUBLIC_*` values are visible to the browser and must not contain secrets.

## Implemented routes

| Route                            | Scope                                                                                                                                  |
| -------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `/login`                         | Email/password login with JWT access token.                                                                                            |
| `/`                              | Role-aware overview, real active-camera preview/count, workspace shortcuts and shared header API/worker status.                        |
| `/account`                       | Current account, role description and change own password.                                                                             |
| `/admin/users`                   | Administrator: list/search/filter users, create accounts, edit names/roles, activate/deactivate and reset another user's password.     |
| `/cameras`                       | All authenticated roles read; administrator creates/edits/archives/restores cameras with location, description and recording timezone. |
| `/history`, `/history/[queryId]` | [Question history](../docs/Query_History.md): own questions, or everyone's with `audit:read`; feedback and evidence export. |
| `/audit`                         | Supervisor/administrator application audit list. Questions are audited in `/history`.                                          |
| `/upload`                        | Administrator: file, active camera and original recording time; upload/retry without indexing.                                         |
| `/library`, `/library/[videoId]` | Filtered archive, private original playback, metadata; administrator edits/deletes/retries.                                            |
| `/queue`                         | Administrator processing requests, waiting positions, stage progress and retry. |
| `/chat`                          | [Investigation](../docs/Investigation_Chat.md): questions, cited clips, timeline. Unavailable until an index is published; labelled sample. |

Navigation and direct route views are permission guarded. Backend JWT/role enforcement remains authoritative. A global Sonner toaster is mounted for all pages, including login; forms also show inline server validation errors. User deactivation and camera archival require confirmation.

## Authentication behavior

The access token is kept in memory and in tab-scoped `sessionStorage` so a page refresh can restore access. It is never put in a URL, persistent `localStorage`, console output or application database. This is a browser storage choice, not a server session. JavaScript can access this bearer token, so future frontend changes must preserve the prohibition on unsafe HTML and avoid introducing script injection.

There is no refresh token. Expiry/401 clears local credentials and returns to login. A late response from an older token cannot log out a new sign-in. Logout discards the local token; it does not invalidate a copied bearer token. Password changes/resets are enforced by the backend's account token version. The frontend re-reads `/api/auth/me` on window focus/return to a visible tab and after an administrator edits their own display name. Backend authorization reads the current active account and role on every protected request.

## Components and styling

Official [shadcn/ui](https://ui.shadcn.com/docs/installation/manual) registry primitives were added with `shadcn@4.22.1` and adapted to the documented palette. Components live in `src/components/ui/`; `components.json` preserves the registry configuration. Current registry components use `radix-ui` and `cn`. Tailwind uses `@tailwindcss/postcss` in `postcss.config.mjs`. Manrope Variable ships locally through `@fontsource-variable/manrope`; builds do not fetch Google Fonts.

The redesigned interface takes its visual direction from the local web-semantique backoffice: a forest sidebar, sage accents, white list panels and stronger typography. The 252px desktop sidebar becomes a keyboard-accessible navigation dialog below 1024px. Login, overview, account, camera/user management, audit and unavailable-feature screens share this system.

Use shared `Brand`, `EvidenceGraphic`, `PageHeading`, `EmptyState`, `LoadError`, `LoadingRows`, `Pagination` and centralized API/error handling before adding alternatives. Brand assets live in `public/brand/`; provenance and the durable design tokens are recorded in the root design documentation.

Formatting: `docker compose exec front npm run format`. Optional verification: `docker compose exec front npm run typecheck` or `docker compose run --rm --no-deps front npm run build`. Dependency changes require rebuilding the image. See [Containers](../docs/Containers.md) for details.

Per the user's request, this authentication/camera implementation was not exercised with tests, a build, a typecheck or browser automation. Dependency installation and source formatting were performed; runtime behavior remains for the user to verify.

The later containerization/proxy change was also not built, started or tested, at the user's request.

The subsequent full UI redesign was source-edited and formatted only. Tests, builds, typechecks, API requests and browser checks were not run, following the same user instruction.

The [recording-library slice](../docs/Recording_Library.md) adds real uploads, filtering, playback and metadata actions. Header service presence polls automatically with green/red icons; worker presence is standby only. Audit responses render names. New Python dependencies require rebuilding the stack and running migration 0002. No build/typecheck/browser/API tests were run for this change.

Upload formats come from the backend upload-policy endpoint, including `.mpg` / `.mpeg`. These originals can be stored and thumbnailed; the interface explains that MPEG browser playback may require an H.264 MP4 copy. The app does not transcode complete recordings during upload.

## Recording player

The recording detail page uses the reusable `src/components/recording-player.tsx`, integrating [Video.js](https://videojs.org/docs/guides/installation/react) through `@videojs/react@10.1.0` (Apache-2.0). It uses the packaged Neutral skin and native HTML video adapter, with local CSS matching RecallCam's sage accents and Manrope. No external video host, CDN script or analytics extension is configured.

Controls include scrubbing, time display, volume, playback speed, keyboard shortcuts, touch seeking, fullscreen and picture-in-picture subject to browser capabilities. Focus the player for shortcuts; the page includes a reference. It keeps the complete image visible without cropping. Captions, preview storyboards and multiple quality renditions require actual supplied tracks/sources; none are generated or invented here. MPEG/container decoding still depends on the browser.

An explicit Open player action obtains a private temporary URL. Refreshing it snapshots position and playback preferences in memory, remounts for a changed source and restores after metadata loads. Previously playing media attempts to resume; blocked autoplay asks the user to press play. The shared handle exposes `seekTo(seconds)` for future original-relative evidence navigation and accepts a seek before metadata is available. This does not implement citations, RAG or event timelines.

After the dependency update, rebuild/recreate only the frontend from the repository root:

```sh
docker compose build front
docker compose up -d --no-deps front
```

Player integration was source-edited and formatted; no tests, typechecks, builds, playback requests or browser checks were run, following the user's instruction.

The subsequent [explicit playback-preparation feature](../docs/Playback_Preparation.md) offers administrators **Prepare playback** after a format/decoding failure, displays durable queued/running/ready/failed status and supports retry. Other roles can read status and view completed copies. Network failures suggest refreshing the link instead. The player prefers a prepared H.264 MP4 when available, labeling it **Viewing MP4 copy** and retaining original metadata. No upload/error handler automatically queues work, and no AI indexing starts. Python dependency rebuild and migration 0003 are required; frontend source changes hot reload. This change was also not tested/built/run by the agent.

## Browser speech dictation

The investigation composer can dictate questions entirely in the browser with
`@huggingface/transformers@4.4.0` (`automatic-speech-recognition`). The dedicated Web
Worker (`src/lib/speech/worker.ts`) lazily loads `onnx-community/whisper-base` with
quantized weights, preferring WebGPU (q4) and automatically falling back to WASM CPU
(q8), then to the lightweight `Xenova/whisper-tiny` fallback. Downloaded model weights
are cached by the browser's Cache API and reused while the page remains open. The
multilingual model supports English, French and Arabic; a compact selector beside the
microphone passes the chosen language code to each Whisper chunk (English by default).

Microphone audio is captured with `getUserMedia` and an inline AudioWorklet, converted
to mono 16 kHz PCM with a streaming resampler and processed in sequential 4-second
rolling chunks with a 1-second overlap, without overlapping inference jobs. Silent
chunks are skipped by an energy gate. Whisper tokens stream through a
`WhisperTextStreamer` into a temporary live-transcript preview above the composer;
shared audio overlap is deduplicated from both the preview and the committed text, which
is appended without replacing the existing draft. The draft stays editable and is sent
only after explicit submission. Audio never leaves the browser,
is not persisted, and no backend, worker service, container or endpoint changes are
required. Permission denials, unsupported browsers and model/inference failures show an
inline message and keep the current draft. First use needs network access to download
the quantized model weights (and Transformers.js runtime assets) from their configured
upstream locations; only text approved in the composer reaches the chat API.

Speech modules live under `src/lib/speech/` (`audio`, `transcript`, `session`,
`models`, `protocol`, `capture`, `client`, `worker`, `errors`, `use-speech`) with Node
unit tests under `tests/speech-*.test.mjs`. See [Investigation interface](../docs/Investigation_Interface.md#browser-speech-dictation)
for interaction and privacy details.
