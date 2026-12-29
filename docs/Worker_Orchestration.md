# P03 sequential worker

## Try it in the app

Start the [Compose services](Containers.md) with migration 0005. Sign in as an administrator. Choose **Process** on two different ready recordings in the library. Open **Processing queue**. In an initially empty queue, the first job has position 1 and the second has position 2. The [P02 outbox](Indexing_Queue.md) changes **Awaiting dispatch** to **Waiting** after Redis acknowledges the job. Refreshing the page or reopening the recording preserves the request.

The [full processing runtime](Full_Processing_Pipeline.md) now connects all seven real stages and a claim-bound publisher. A complete captured profile and camera configuration allow the oldest explicitly queued job to run. Missing configuration leaves it waiting with zero attempts. This integration awaits user-run acceptance; no live indexing is claimed verified.

The page polls `GET /api/jobs` every five seconds. Its `consumer` field reads a separate 30-second Redis heartbeat at `recallcam:services:indexing`. A missing heartbeat means no recent signal. A Redis read error means status is unknown. The Playback header indicator only covers media presence. Saved jobs remain visible during a Redis outage.

## Execution and recovery

- [Admission](../worker/src/recallcam_worker/claims.py) uses a short PostgreSQL advisory lock across worker processes. The oldest waiting PostgreSQL job must match the canonical Redis head, score and acknowledged outbox record. Missing deliveries wait for repair. The worker locks the recording before the job, following the deletion path.
- The consumer checks for an existing running job before admitting another one. Each attempt gets a unique token and a 60-second lease renewed every 15 seconds. No database transaction spans model inference. Every progress write checks the source, revision, job, active attempt and unexpired lease. A late worker cannot commit after takeover or deletion.
- An expired lease ends the interrupted attempt. Before the third attempt, recovery republishes the same job at its original position. At the limit the job fails. Stage exceptions fail immediately with a safe error. Administrator **Retry** moves a failed job to the tail and retains attempt history and committed progress.
- [Checkpoints](../worker/src/recallcam_worker/checkpoints.py) belong to one job, index revision, configuration revision, stage and originating attempt. Recovery skips completed stages and provides the last committed checkpoint to a partially completed stage. An exact replay of the latest batch is a no-op. Missing batches, changed manifests and decreasing progress are rejected.
- Finalization requires all preceding stages, complete batch progress and a successful P14 validation result for this exact video and index revision. The P15 publisher must confirm the revision switch in the same PostgreSQL transaction as completion. Any failure rolls back publication.

## Connecting a stage

1. Implement the [stage interface](../worker/src/recallcam_worker/pipeline.py) with a job context and batch writer. Use the [P01 contracts](Processing_Contracts.md). The writer exposes effective settings, camera configuration and the most recent checkpoint. Start at batch zero or resume at the next index. Restore any continuity state from the saved manifest.
2. Persist and verify external artifacts first. Use stable, revision-scoped IDs and idempotent writes for objects and vectors. A database rollback cannot undo an external write. Supply a manifest storage reference to `writer.save` with cumulative units, the known total or `None`, and the unit name. Its optional `persist(session)` callback writes database outputs in the checkpoint transaction. Never commit inside the callback.
3. Register the configured handler in `processing_runtime.configured_stages` in the [agreed order](Team_Work_Split.md#worker-sequence-and-ownership). Return a validation result only from finalization. The production [consumer](../worker/src/recallcam_worker/indexing_service.py) supplies `ValidatedRevisionPublisher` as a publisher factory, binding it to each newly admitted claim for atomic publication. Cover cleanup of new outputs in deletion and retention before enabling live execution.
4. Live admission requires all seven stages and the publisher, plus a hash-checked [effective job configuration](Processing_Configuration.md): exact P07 revision, P01 model/prompt versions and captured runtime limits. Incomplete jobs can resolve settings explicitly before any attempt or progress; retries retain attempted inputs. Use `writer.execution_settings(deployment_settings)` for captured limits/model IDs with current HTTP addresses/credentials. All configured production factories use this binding. Never substitute fixtures or silently change retry inputs. Settings readiness alone does not activate indexing.

## Verification

See [disposable lifecycle checks](Full_Processing_Pipeline.md#disposable-lifecycle-checks) for process termination during a batch, lease recovery and Redis loss. The test advances lease expiry in PostgreSQL to avoid a one-minute sleep.

On 17 December 2026 the [integration suite](../tests/test_indexing_worker.py) ran against disposable PostgreSQL and Redis. It covers lock contention, FIFO repair, lease expiry, resume, stale writes, atomic rollback, deletion, mismatched camera and checkpoint revisions, validation and publication gates. Stage handlers and publication are synthetic. Use the [test database instructions](Indexing_Queue.md#verification) with an empty database separate from any manual or browser tests.

A headless Chrome check exercised the production Next.js build, real FastAPI routes, the worker dispatch and consumer loops, PostgreSQL and Redis. It used a test administrator, two synthetic ready recordings and a simulated object storage check. Both jobs reached **Waiting** in order. Clearing the stopped consumer's heartbeat changed the banner on the next poll. The full Compose stack, real uploads, model inference and index publication were outside this check.

The [effective configuration extension](Processing_Configuration.md#verification) passed the full local gate on 20 December 2026 (1,079 tests passed, one skip), including source/camera/FIFO preservation and retry immutability. These remain synthetic processing checks; the real stage registry and publisher are still disabled.

## P15 foundation

Use `FencedStorage(storage, writer)` for every production stage’s uploads. P03
`artifact_write` rejects stale claims/stages and shares the recording lock with
deletion. P13 additionally registers destinations and uses `FencedIndex`; see
[cleanup and the remaining factory handoffs](Index_Cleanup.md).

[ValidatedRevisionPublisher](Index_Publication.md) is now bound to each admitted claim by the production consumer and supplied as its transaction callback. The standalone runner retains inert defaults; it is not the configured production registry. Live execution is enabled for explicitly queued, configuration-ready jobs, but full acceptance remains unverified. P12/P14 use the same recording timezone.

## P17 measurement observer

The consumer wraps admitted attempts with the [P17 observer](Processing_Metrics.md).
It logs accepted-work deltas, stage timings and sampled worker RSS. Resumed baselines
come from durable progress; replays do not inflate counts. Waiting jobs stay unmeasured.
The worker also persists [durable per-attempt snapshots](Processing_Metrics.md#durable-attempt-history)
for the System Health history section. These do not enable indexing/publication.
