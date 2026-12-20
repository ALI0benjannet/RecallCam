# P04 system health dashboard

Owner: Mohamed Elgheith. This supplements infrastructure visibility and the
[P17 attempt measurements](Processing_Metrics.md). It does not enable indexing or
live retrieval, and does not replace the specification's evaluation work.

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

## LM Studio reachability and residency

The Compose/example configuration enables `HEALTH_MODEL_PROBES_ENABLED=true` and
`VLM_STARTUP_WARMUP_ENABLED=true`, following Mohamed Elgheith's 20 December request.
The underlying Settings defaults stay disabled for isolated/programmatic use. The
worker starts checking as soon as its telemetry loop starts; opening a page is not
required. The default collection cadence is ten seconds, accounting for probe time.
The header polls every ten seconds; the full page polls every five. These are snapshots,
not a guarantee that a service will remain available until the next request.

VLM discovery uses LM Studio's [GET `/api/v1/models`](https://lmstudio.ai/docs/developer/rest/list).
A successful bounded response means the server is reachable. Matching the configured
model key or instance ID identifies its `loaded_instances`: an empty list means the
model is available but unloaded; a non-empty list means LM Studio reports it resident.
Missing models, invalid/oversized responses, denied access and unreachable endpoints
are explicit states. Response speed is not used to infer loaded state.

LLM discovery remains **GET only**, using the native models endpoint or OpenAI-compatible
`/v1/models`. No LLM load or generation request is made, including when the LLM model
ID is empty. A reachable server with no chosen LLM is labelled accordingly; actual
question answering still needs `LLM_MODEL_ID`.

When enabled for native LM Studio, a separate worker daemon sends one small stateless
`/api/v1/chat` request through the existing HTTP VLM adapter. This uses **JIT loading**;
there are no load, unload, download or model-administration calls. The image is a
stdlib-generated plain grey 64×64 PNG, with an instruction to reply OK, at most 64
output tokens and no retries inside that request. No footage, captions, questions,
history or user information is sent. Existing configured credentials apply; history
is disabled and integrations are empty.

Warm-up takes P03's PostgreSQL admission advisory lock and checks that no indexing
job is running. It holds that lock while warming, so new indexing admission waits,
and releases it on every exit. A busy pipeline defers warm-up; GET probes continue.
This uses a dedicated database connection and daemon, so ordinary health collection
and application responses continue while the server loads the model. Warm-up timeout
and retry delay are configured by `VLM_WARMUP_TIMEOUT_SECONDS=180` and
`VLM_WARMUP_RETRY_SECONDS=30`. Only one warm-up per collector can be in flight;
the shared idle slot and successful-instance marker avoid duplicate worker requests.

A secret-free Redis marker remembers the last successful synthetic warm-up for the
reported loaded instance set for up to one day. An observed unload invalidates it;
a changed instance set needs another idle warm-up. Markers store no prompts, images,
output text or URLs. A post-warm discovery must confirm residency before success is
recorded. Warm-up is not repeated on every poll and does not change LM Studio's idle eviction
settings. An observed unload schedules another idle warm-up. Neither discovery nor
warm-up guarantees inference accuracy or future latency.
A restart/reload entirely between polls may reuse the same reported instance IDs;
the warm timestamp is a historical check, while residency comes from the latest GET.

The authenticated header and System Health show server reachability, VLM loaded state,
loading/warming, deferred warm-up and failures separately. Green means reachable/loaded
as labelled; amber means unloaded/warming/deferred; red means unavailable or failed.
Stale telemetry clears model certainty. URLs, credentials and raw provider errors are
not exposed. Other configured API styles receive reachability checks only; this startup
warm-up/residency adapter is specifically for native LM Studio.

The full local validation runner explicitly disables both model flags in its disposable
stack. Functional tests mock HTTP and create no native model requests.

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
resource charts and retry/rate aggregates remain pending. [P17 processing history](Processing_Metrics.md#durable-attempt-history)
adds a separate PostgreSQL-backed attempt/stage section to this page. A green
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


20 December 2026, `feat/p04-lmstudio-readiness`: worker idle JIT warm-up, bounded native
discovery, LLM GET-only checks, header model indicators and health states implemented.
The full local gate passed on macOS ARM64/Linux containers: **1,054 passed, one opt-in
skip**, all 37 processing contracts, migrations through 0012 without drift, Ruff/Black,
service/storage checks, frontend typecheck/build and disposable cleanup. The complete
rerun includes the unload/reload retry correction. The real `.env` was synchronized
by key with the example (84 keys, no missing declared Settings/Compose inputs),
preserving secrets/model choices; `LLM_MODEL_ID` remains unset until a text model is selected.

The development Compose stack was rebuilt/recreated with persistent volumes preserved.
At 11:51 UTC on 20 December the actual worker published VLM `ready`, `connected=true`,
`loaded=true`, with a successful synthetic warm-up timestamp at 11:51:31 UTC. LLM
was `reachable`, with the explicit no-selected-model message. This is a native startup
integration smoke check, not a caption-quality or latency benchmark. The protected
header/page has not had an authenticated visual review; frontend build/typecheck and
role-aware API fresh/stale-state tests passed.

20 December 2026, P17 durable history: the administrator history endpoint, per-attempt PostgreSQL reports and dashboard section passed the full local gate (1,109 passed, one skip). Fixture-only headless Chrome checks covered desktop/mobile, keyboard disclosure, empty/error/recovery states and responsive page width; they fixed an existing grid minimum-width issue. No real database demo records or native model requests were used. See [P17 verification](Processing_Metrics.md#durable-history-verification) for limits.
