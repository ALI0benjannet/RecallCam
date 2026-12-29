# P17 processing measurements

Owner: Mohamed Elgheith. Attempt collection, durable history, queue waiting time and
revision-scoped whole-video totals, indexing HTTP model-call measurements and dashboard
resource history/activity aggregates are implemented. Real benchmarks remain pending.

## Measurement foundation

The [checkpoint observer](../worker/src/recallcam_worker/metrics.py) is connected to
the consumer for admitted indexing attempts. It changes no stage registration,
retry, checkpoint or publication policy. Waiting jobs produce no pretend measurements.
One `Processing metrics` JSON record is logged when an attempt succeeds, is interrupted
or loses its claim. It contains job/video/revision IDs, attempt number, the captured
secret-free ProcessingConfig and OS/architecture/Python/OS-visible CPU information.
It excludes storage references, claim tokens, hostnames, credentials and raw errors.
This is an internal log format, not a frozen P01 contract or a publication receipt.

Each stage records status, monotonic wall time, worker-process CPU seconds, newly
accepted batches/units, their unit label, newly committed units per second and maximum
sampled worker RSS. Completed stages skipped on recovery are identified explicitly.
Resumed baselines come from durable progress. Exact batch replays and rejected saves
add no work. Unknown resumed baselines produce unknown throughput. Observation errors
do not change processing outcomes. Stage timing starts after admission and includes
batch persistence and completion/publication work.

## Limits and remaining work

- Individual reports describe an attempt; the administrator history additionally aggregates
  every attempt in the same job/revision. Unit throughput measures accepted checkpoint
  progress, not raw model speed; uncommitted work and cache effects need separate attribution.
- CPU and RSS cover the Python worker process and its other threads, excluding FFmpeg
  children and external VLM/LLM servers. RSS samples at start, accepted batches and end
  can miss short peaks. Missing Linux `/proc` counters remain unknown, not zero.
- OS-visible CPUs describe the execution environment, not physical host capacity or
  container quotas. GPU time/memory, provider pricing/cost and accuracy remain outside
  current collection. Indexing VLM/LLM HTTP latency and reported usage are collected below.
- A crash can leave the last progress sample without a final report, or no report
  at all. The history API labels these incomplete/unavailable rather than successful.
  Partial retry totals preserve these gaps; per-attempt unit counters are not summed
  across different unit types, and lease duration is never substituted for measured work.
- P05 representative footage comes from Gheith Mahmoud; actual stage owners provide
  their measurements. Ali owns perception/count/attribute accuracy. Synthetic stage
  tests do not establish real processing speed or model quality.

## System-health dashboard

Mohamed Elgheith subsequently authorized the [P04 dashboard](System_Health.md), with
administrator Overview shortcuts, a dedicated page, worker-owned ephemeral collection
and a protected snapshot/count API. It displays container resources, connections and
durable job states. Its **Processing history** section additionally displays the
per-attempt records described below. Physical-host/external-model resources, resource
history charts and retry/completion-rate aggregates are described below. Physical-host
and external-model resource history remain unavailable.

## Indexing model-call measurements

P17 observes the shared VLM/LLM HTTP adapters only within an admitted worker indexing
attempt. A context-local receiver is installed around the sequential pipeline and reset
on every exit. The active stage receives one measurement per **physical HTTP attempt**,
including transport failures, rejected requests, invalid responses, provider retries,
route fallbacks and content-correction requests. Backoff waits remain part of stage
elapsed time, but are excluded from HTTP latency. Success means a valid adapter reply,
not a factually correct caption/summary: later content validation may still reject it.
Cached captions, static coverage without inference and skipped completed stages make no
HTTP calls. Query-time SDK requests and manual model checks are outside this P17 scope.

The bounded aggregate stores only role (`vlm`/`llm`), request/failure counts, total and
maximum latency, input/output token sums and separate counts of requests reporting each
usage field. Mean latency is total latency divided by observed requests, including failed
ones. No individual request history, prompts, images, answers, URLs, API keys, route/project
names or provider error bodies enter the measurement. Model/settings provenance stays in
the existing captured processing settings; role-level totals can span configured routes.

OpenAI-compatible `usage.prompt_tokens`/`completion_tokens` and native-adapter
`stats.total_input_tokens`/`total_output_tokens` are optional. Only nonnegative integer
counts up to 10^12 are accepted. Missing/malformed values remain **unknown**, while a
reported zero stays zero. A sum with partial coverage is labelled with `reported/requests`
counts; no missing usage is estimated. Reported usage on an invalid reply can still be
counted. Provider token semantics may differ and totals are not billing receipts.

Measurements reuse version-1 internal JSON reports and `processing_measurements`; no P01
contract or database migration changes. New reports carry `model_calls` per stage and
attempt. Old reports default to null, distinct from a new observed empty list. Writes
reuse `PROCESSING_METRICS_INTERVAL_SECONDS` and the existing claim-fenced, best-effort sink;
observer failures do not change inference or checkpoint outcomes. Crashes can lose recent
calls or final saves, so partial reports remain lower bounds.

The administrator history exposes per-attempt model calls, and whole-video totals merge
one latest snapshot per attempt across the same job/revision, independent of pagination.
`model_call_measured_attempts` shows report coverage; it does not certify complete capture
when an attempt is incomplete. Existing deletion/retention and authorization rules apply.
System Health includes model-call disclosures on attempts and whole-video totals.

## Resource charts and recent activity

The existing worker collector additionally appends resource-only samples to Redis under
`recallcam:services:resource-history`. One atomic append/trim/expire transaction keeps at
most 360 samples, with a one-hour expiry. The protected health API returns only samples
from the last hour, ordered and deduplicated by collection time; malformed, future,
naive-time and oversized values are discarded. A failed history read has an explicit
unavailable state, separate from a successfully read empty window. Reads do not collect resources or infer.
History is ephemeral and cannot be attributed to a specific indexing job; container
restarts can share the retained window, and Redis loss clears it.

System Health shows CPU and container-RAM charts with time labels, a 0–100% CPU scale,
an observed-peak RAM scale and an expandable exact-sample table including worker RSS.
Unknown values and gaps over 90 seconds break the line; none are filled with zero.
The existing snapshot freshness warning also accompanies old history. No recent samples
has a specific empty state. Existing health polling, authorization and failure toasts
remain in use. Collection does not enable automatic model probes.

The processing-history response also includes canonical **last-24-hour activity** across
all retained recordings and pages: admitted attempts, starts with attempt number >1,
successful revisions and currently failed revisions finished in that period. The UI
derives retry share from starts (unknown when there are none), and successful revisions
per hour over the fixed 24-hour window, not stage-unit or source-video throughput.
Requeueing clears a job's terminal outcome, so these failed-revision counts are not a
historical tally of every failure. Deleting recordings are excluded. Request-time SQL
retains the two-second statement limit and needs neither model services nor a scheduler.

No new environment keys, dependencies, migrations or provider-specific implementation
are needed. `.env.example` documents collection beside the existing snapshot/health
intervals. Old reports are never backfilled with invented calls or usage.

## Durable attempt history

Migration `0013_processing_measurements` adds one `processing_measurements` row per
P03 attempt, keyed by `job_attempts.attempt_id`. The worker alone writes it. The
existing observer saves at admission, stage boundaries and attempt exit. Accepted
batch progress saves at most once per `PROCESSING_METRICS_INTERVAL_SECONDS` (default
5, range 1–60); exact replay saves add neither batches nor units. There is no backend
scheduler, new queue or polling model request. Long model calls may leave an older
sample until the next checkpoint; the UI shows the last database save time.

The [typed internal report](../shared/src/recallcam_shared/processing_metrics.py)
preserves the original log's version 1 and secret-free P01 model/settings provenance.
It adds no fields to frozen processing contracts. The [worker sink](../worker/src/recallcam_worker/metric_store.py)
checks claim token, attempt, source/revision and report identity, rejects old samples
and premature success, and cannot reopen a terminal sample or recreate a deleted
recording. Writes use separate short transactions with 500 ms lock/2 s statement
limits. Failed writes warn generically and never change checkpoint acceptance,
publication or retry behavior. Missing final writes are explicitly possible.

Progress writes need the live claim. Terminal samples describe only that attempt;
canonical attempt status stays in P03. Lease expiry or recovery without a final
report is **Incomplete report**, not zero time or a successful run. An attempt can
have **No valid report** if the process died before its first write or data is invalid.
Reports are never fabricated for waiting jobs and existing logs are not backfilled.

`GET /api/services/processing-metrics?page=1&page_size=10` requires administrator
`models:manage`, validates pagination (maximum 100) and sets `Cache-Control: no-store`.
It reads PostgreSQL without Redis/model dependencies. It returns names, canonical
attempt status, last sample time, elapsed/CPU seconds, maximum sampled worker RSS,
stage-level accepted units/rates, model versions and worker OS/architecture/Python.
It excludes claim tokens, worker host IDs, storage references, raw errors, endpoints,
credentials and raw job configuration. Stage rows follow processing order. Skipped
stages have no invented timings. Unknown units/counters remain unknown.

System Health polls this history separately every ten seconds while visible,
with bounded/cancellable requests, pagination, expandable stage/model details and
shared top-right refresh/failure toasts. Failures clear history values, while other
health panels can continue. The empty state explains that indexing admission is
required. No development/demo measurements are inserted into the running app.

Deleting a recording hides its attempt history immediately when marked deleting;
physical deletion cascades video → job → attempt → measurement in PostgreSQL.
Opt-in recording retention follows the same path. Measurements have the recording's
retention lifetime; there is no new independent background cleanup policy.

The full stage registry and publisher are connected; a real processing/publication
receipt is recorded in [team testing](Team_Testing.md). Representative benchmarks still
need P05 footage and actual stage executions. Synthetic integration checks validate
measurement behavior, not the specification's indexing-speed or model-accuracy targets.

## Queue waiting and whole-video totals

Migration `0016_processing_queue_wait` adds nullable `jobs.queued_at` and
`job_attempts.queue_wait_seconds`. New jobs get a database-clock enqueue timestamp;
manual retries and worker lease recovery reset it once when requeued. Re-dispatch,
configuration resolution and repeated Retry requests for an already waiting/running job
do not reset it. At admission the worker durably captures the database-clock difference
on the attempt, and includes it in the existing version-1 measurement report. Thus queue
wait includes outbox dispatch, unavailable configuration and worker admission delays.
Time between failure and a later manual Retry is not queue time. Recovery starts its new
queue interval when the expired attempt is recovered, not at the last heartbeat.

Existing jobs/attempts remain null: the migration deliberately does not backfill a
fictional timestamp or infer queue time from `updated_at`. Negative clock differences
remain unknown. Canonical admission wait survives a missing best-effort metrics report.
No frozen P01 schema, Redis payload, processing order or claim policy changes.

The existing administrator history response adds `queue_wait_seconds` per attempt and
`job_totals` for its job/revision. Totals include **all attempts**, even on other pages:

- `measured_processing_seconds` and `measured_worker_cpu_seconds` sum the latest valid
  snapshot once per attempt; stage times exclude stages marked already completed.
- Maximum sampled worker RSS is a maximum across attempts, never a sum.
- `queue_wait_seconds` sums known admission waits; `queue_wait_measured_attempts` states
  coverage. A partial known sum is not presented as complete queue coverage.
- `pending_queue_wait_seconds` measures the current wait of a requeued job separately;
  it is not added again to the already admitted queue waits.
- `turnaround_seconds` spans the original Process request to the job outcome, or to the
  current response for an active job. It includes queueing, recovery downtime and delays
  before a manual retry. It is distinct from measured worker processing time.
- Measurement state is `complete`, `in_progress`, `partial` or `unavailable`. Complete
  describes measurement coverage, not processing success: a failed job can have complete
  timing. Crashes or lost final writes leave lower-bound partial totals even after a
  subsequent successful retry. Missing reports never count as zero work.

A fresh Process request/reprocessing revision has its own totals; we never combine
incompatible revisions or count footage duration once per retry. We do not aggregate
unit counters or rates across stages, infer GPU/server costs, or treat time as an
accuracy measurement. Reads use one bounded-by-page-job-IDs query for related attempts,
retain the existing database statement timeout and require no scheduled API task.

System Health exposes these totals in **Processing history → Whole-video totals** under
each attempt, alongside its individual queue wait. Shared disclosure, loading/error,
pagination, top-right notification and polling behavior remain unchanged. Deleted
recordings are excluded from both attempts and totals. There are **no new environment
variables**; existing `PROCESSING_METRICS_INTERVAL_SECONDS` and dashboard refresh rules
apply. After updating code, apply migration 0016 before restarting backend/worker; the
normal Compose migration dependency handles this on deployment. No service restart or
migration of the developer's application database is part of the local checks.

## Verification

See [29 December deployment measurements and Gemini spot checks](Live_VLM_Verification.md) for the recorded scope and limits.

Synthetic checks cover replay/resume baselines, failed saves, skipped stages, unknown
counters, safe JSON reports, monitoring errors and waiting-job admission. A disposable
PostgreSQL case checks real lease recovery and restored unit baselines.

18 December 2026, `feat/p17-processing-metrics`, based on main `f68371f`:
`python3 scripts/check.py` passed on macOS ARM64, with **732 tests passed** and one
pretrained-model opt-in test skipped. All seven new metric cases ran, including actual
PostgreSQL recovery with synthetic outputs. All 37 frozen contracts matched; migrations
through 0008 had no schema drift; Ruff/Black, frontend typecheck/production build,
service checks and disposable cleanup passed. No dependency, migration or environment
changes were needed. There are no real-model or processing-performance claims.

### Durable-history verification

On 20 December 2026, isolated headless Chrome checks rendered the actual System Health route at 1440×1000 and 390×844 using intercepted, clearly labelled API/authentication fixtures. Filled, empty, failed-load and refresh-recovery states, keyboard disclosure and page-width checks passed. The check exposed and fixed an existing health-grid minimum-width issue on mobile. No real accounts, database demo rows, footage or model requests were used. The Impeccable context launcher was unavailable because its engine cache could not be created; existing product/design context and the skill’s documented fallback guided review. The final full local gate passed on macOS ARM64/Linux containers: **1,109 passed, one skipped**, Ruff/Black, all 37 frozen schemas, migrations through 0013 without drift, offline worker runtime, service/storage checks, frontend typecheck/production build and disposable cleanup. Environment key parity and changed documentation links passed. These checks do not establish native-model throughput, real indexing or publication.

### Queue/totals verification

Implemented on `feat/p17-video-processing-totals` from main `5e7c818`. Focused cases
cover queue admission, manual retry idempotency, lease recovery, historical unknowns,
clock reversal, complete/partial timing, skipped stages, RSS peaks, pagination,
separate revisions, malformed reports and existing authorization/deletion checks.
`python scripts/check.py` passed: **1,392 Python tests passed, 3 skipped**, plus
**10 frontend tests**, Ruff/Black, 37 frozen contracts, migrations through 0016 without
schema drift, container/service/storage checks, frontend production build and disposable
cleanup. Focused host checks passed 10 cases with 7 database-only cases skipped there;
the full gate ran the PostgreSQL cases. Changed documentation links and Impeccable
mechanical checks passed. Main remained at `5e7c818` before merge. No browser checks,
real-provider requests, model downloads or developer-database changes were performed.

### Model-call and dashboard verification

Implemented on `feat/p17-model-call-metrics` from latest main `f56757c`. Final
`python scripts/check.py` passed: **1,711 Python tests passed, 3 skipped**, Ruff/Black,
37 frozen schemas, migrations without schema drift, container/storage checks, TypeScript,
frontend production build and disposable cleanup. `npm test` separately passed all
**11 frontend tests**; changed-file Prettier, documentation links, whitespace and
Impeccable layout detection passed. Main was re-fetched and unchanged before this gate.

Mocked adapter cases cover physical retries, transport/authentication/invalid-response
failures, native/compatible usage, unknown versus zero counts, malformed usage, privacy,
nested context cleanup and receiver failures. PostgreSQL cases cover consumer/stage
binding, collection reset after an attempt, failed metric persistence, crash/retry
aggregation across pages, repeated-snapshot idempotency, historical unknown usage and
canonical retry counts. Disposable Redis verifies bounded/expiring resource history and
read-only retrieval; deterministic checks reject invalid/expired/future samples and
distinguish read failure from an empty window. Frontend checks preserve chart gaps and
known zero values. Existing authorization/deletion tests remain in the full suite.

No browser/rendered checks, real model calls, model downloads, deployment restarts or
developer-database changes were performed. New call metrics require future indexing
attempts on the updated worker; historical usage is not recoverable. Resource history
fills as the updated collector runs. These checks establish accounting/integration with
synthetic inputs, not provider billing, real inference speed or model quality.
