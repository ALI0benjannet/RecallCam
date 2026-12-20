# P17 processing measurements

Owner: Mohamed Elgheith. Attempt collection and durable history are implemented and
verified with synthetic integration checks. Real benchmarks remain pending.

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

- Reports describe an attempt, not whole-video totals across retries. Queue waiting
  time is currently null. Unit throughput measures accepted checkpoint progress,
  not raw model speed; uncommitted work and cache effects need separate attribution.
- CPU and RSS cover the Python worker process and its other threads, excluding FFmpeg
  children and external VLM/LLM servers. RSS samples at start, accepted batches and end
  can miss short peaks. Missing Linux `/proc` counters remain unknown, not zero.
- OS-visible CPUs describe the execution environment, not physical host capacity or
  container quotas. GPU time/memory, model-call latency, cost and accuracy are pending.
- A crash can leave the last progress sample without a final report, or no report
  at all. The history API labels these incomplete/unavailable rather than successful.
  Multi-attempt totals, queue-wait measurements and whole-video performance remain
  future work; per-attempt records must not be summed across different unit types.
- P05 representative footage comes from Gheith Mahmoud; actual stage owners provide
  their measurements. Ali owns perception/count/attribute accuracy. Synthetic stage
  tests do not establish real processing speed or model quality.

## System-health dashboard

Mohamed Elgheith subsequently authorized the [P04 dashboard](System_Health.md), with
administrator Overview shortcuts, a dedicated page, worker-owned ephemeral collection
and a protected snapshot/count API. It displays container resources, connections and
durable job states. Its **Processing history** section additionally displays the
per-attempt records described below. Physical-host/external-model resources, resource
time-series charts and retry/rate aggregates remain pending.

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

The full stage registry and publisher remain disabled. Real measurements/evaluation
still need P05 representative footage and actual stage executions, including P13/P14
from Gheith Mahmoud before P15 publication. Synthetic integration checks validate
measurement behavior, not the specification's indexing-speed or model-accuracy targets.

## Verification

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
