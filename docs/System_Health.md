# P04 system health dashboard

Owner: Mohamed Elgheith. This supplements infrastructure visibility and the
[P17 attempt measurements](Processing_Metrics.md). It does not enable indexing,
retrieval or inference, and does not replace the specification's evaluation work.

## Application flow

Administrators see three Overview cards: waiting jobs, worker-container RAM and
infrastructure connections. Each opens **System health** (`/system-health`), also
available in the Management menu. The dedicated page shows resources, service
connections, durable indexing/playback counts, active indexing stages and registered
media sizes. The existing camera preview and header connections remain available.

`GET /api/services/metrics` requires the existing administrator-only `models:manage`
permission; navigation, direct-route access and the API enforce this policy. The API
sets `Cache-Control: no-store`. PostgreSQL/authentication failure produces an error,
not a healthy dashboard. No credentials, endpoint URLs, raw SDK errors, storage keys
or processing configuration are returned.

The frontend polls every five seconds while visible, with an eight-second request
timeout, cancellation and no overlapping polls. Returning to a visible tab clears the
old display and refreshes it. Request failures clear the displayed data; repeated
polling failures produce one toast per outage. Manual Refresh uses the shared top-right
notification pattern. The API response and worker collection times are separate.

## Worker-owned collection

The existing media worker starts a separate `system-health` thread. It samples resources
and probes configured services, then publishes a small validated JSON snapshot under
`recallcam:services:telemetry` with a 120-second Redis expiry. This is ephemeral telemetry,
not a job payload or durable performance history. No footage or model outputs enter it.
The backend only reads snapshots and performs request-time SQL aggregates; it starts
no scheduler, background task or collector.

Collection waits `HEALTH_COLLECTION_INTERVAL_SECONDS` (default 10, range 5–30) after
each pass. Probe time adds to that interval. Freshness uses the sample's start time:
after three configured intervals it is stale, and expiry/missing/malformed snapshots
or Redis failures are unavailable. Stale values retain their collection time and warning;
service indicators cease to claim current health. Standby mode does not collect.

Probes use separate bounded connections and do not hold indexing claims. PostgreSQL
uses `SELECT 1`, Redis uses PING, Qdrant uses `/readyz`, and S3 uses HEAD on the private
bucket. S3/HTTP/Redis probe timeouts are one second and SDK retries are disabled;
database connect and statement limits are two seconds or less. Failures are redacted
and cannot change processing outcomes. Deployment verification additionally checks
fresh telemetry and all four core probes against its disposable services.

`HEALTH_MODEL_PROBES_ENABLED=false` is the default in Compose and `.env.example`.
With explicit opt-in, configured VLM/LLM services receive only GET model-discovery
requests: `/api/v1/models` for native LM Studio, `/models` relative to an OpenAI-compatible
`/v1` base. Responses are streamed and closed without reading their bodies. There is
no inference, model load/unload, image transmission or benchmark. A successful discovery
request means the endpoint is reachable; the selected model and inference remain
unverified. Disabled/unconfigured discovery is **not checked**, not unhealthy.

## What the measurements mean

| Value | Scope and limits |
| --- | --- |
| CPU | Linux cgroup v2 CPU usage between samples, normalized to quota/available CPUs; first or unsupported sample is unknown. Not host CPU or native model usage. |
| RAM | cgroup v2 current memory and optional finite limit, covering the worker container including children/cache as accounted by Linux. Unlimited/unsupported limits stay unknown. |
| Worker RSS | Parent worker Python process, excluding separate FFmpeg/RQ children and native model services. |
| Scratch usage/capacity | Filesystem backing `DATA_DIR`, possibly shared with other volumes/workloads. Not scratch-directory size or object-storage bucket usage. |
| Waiting/running/failed/done | Current PostgreSQL indexing and playback job records. Waiting includes pending dispatch. Redis failure never turns a durable queue into zero jobs. |
| Current stage | Running indexing jobs joined to their durable stage counters. Unknown totals remain unknown; this is not a whole-video completion percentage. Up to ten running rows are returned. |
| Registered media | Ready-original byte sizes and registered-artifact byte sizes from PostgreSQL. Excludes unregistered objects, bucket capacity, indexes and database files. |

There is no Docker socket mount, host agent, new dependency or migration. Physical
Mac/Windows CPU/RAM, GPU/VRAM, model-server RAM, object-store capacity, historical
charts, retry/rate aggregates and durable P17 metric reports remain pending. A green
service connection does not establish published indexes or a functioning query pipeline.

## Verification

Feature-specific checks cover cgroup deltas and missing counters, first samples,
probe privacy/read-only behavior and opt-in discovery, snapshot expiry/freshness/clock
skew, malformed/absent telemetry, collector publication and authenticated PostgreSQL
job/stage views with Redis unavailable.

18 December 2026, `feat/p04-system-health-dashboard`, based on main `77793d8`:
`python3 scripts/check.py` passed on macOS ARM64: **746 passed, one opt-in skip**,
including all 14 new health cases. All 37 frozen contracts matched, migration 0008
had no drift, Ruff/Black, offline worker runtime, frontend typecheck/production build,
service probes and disposable cleanup passed. The worker's actual container CPU/RAM
counters and all four core probes were observed in the disposable stack.

The existing development services were recreated without deleting volumes. Their
read-only deployment checks passed, including fresh telemetry and the frontend API
proxy. A browser check confirmed that refreshing the development server resolved its
stale module graph and restored the login page. The protected dashboard was not
visually reviewed because no browser login credentials were used. Its API authorization,
real PostgreSQL counts and stage fields were checked with synthetic accounts/records
in the disposable test database. No native model inference, footage processing or
physical-host measurements were performed.
