# P17 processing measurements

Owner: Mohamed Elgheith. Partial foundation; real benchmarks remain pending.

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
- Logs are not durable queryable metrics. A crash can produce no final report; that
  means unknown, not success. Persistence, retention, multi-attempt totals, queue-wait
  measurements and interrupted-run coverage remain future work.
- P05 representative footage comes from Gheith Mahmoud; actual stage owners provide
  their measurements. Ali owns perception/count/attribute accuracy. Synthetic stage
  tests do not establish real processing speed or model quality.

## System-health dashboard

Mohamed Elgheith subsequently authorized the [P04 dashboard](System_Health.md), with
administrator Overview shortcuts, a dedicated page, worker-owned ephemeral collection
and a protected snapshot/count API. It displays container resources, connections and
durable job states. This does not expose or persist the attempt reports described above.
Physical-host/external-model resources, historical measurements and retry/rate aggregates
remain pending. See the dashboard guide for freshness, resource scope and verification.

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
