# Full processing integration (P03/P11/P15)

Mohamed Elgheith's integration connects the existing team modules in the normal
worker. The branch starts from main `6ffb6c3`, is merged with the latest `origin/main`
(including the shared processing baseline), and had its Compose worker and backend
rebuilt and recreated on 21 December 2026. A real recording subsequently completed
all seven stages and was published; see [acceptance evidence](Team_Testing.md).

## What Analyze does

Upload still only stores the original and its metadata. The administrator's explicit
**Process/Analyze** action calls `POST /api/videos/{video_id}/process`. The backend
saves the job, configuration, seven stage records and outbox. The worker dispatches
its identifier to Redis and admits one video globally. The existing queue page
polls durable status; the browser never waits for the indexing task to finish.

The [production registry](../worker/src/recallcam_worker/processing_runtime.py)
assembles these handlers for that worker:

| Stage | Stored inputs and resulting work |
| --- | --- |
| `prepare` · P06 | Original → FFprobe timeline, provisional chunks, stored candidate JPEGs and batch manifests. |
| `perception` · P08/P09 | 5 FPS by initial policy → CV/tracking, attributes, PostgreSQL tracks/events, activity and redundancy decisions, final chunks/selections. |
| `visual_embeddings` · P10 | Retained stored frames → SigLIP vectors pooled per final chunk, saved in manifests. |
| `captions` · P11 | Selected frames and supported events → HTTP VLM captions; explicit static coverage without a caption where selected. |
| `summaries` · P12 | Committed chunks/selections, caption coverage, tracks/events → HTTP LLM summaries, stored in PostgreSQL and object storage. |
| `text_embeddings` · P13 | Captions/summaries → E5; visual/text vectors and BM25 entries → Qdrant, with destination inventory and manifests. |
| `finalize` · P14/P15 | Read actual stored outputs and Qdrant points → validate → atomically publish the revision and mark the job successful. |

The stage completes across the video before the next begins. CV and encoders are
constructed inside their stage invocation, rather than preloaded with the registry.
After a stage returns, its local model references go out of scope and the runtime
collects cycles/releases unused Torch device-cache allocations. This does not promise
that the OS returns all RSS immediately. HTTP clients close at stage exit. Externally
served VLM/LLM weights remain under their server's resource policy; they are never
loaded into FastAPI or the worker.

`pipeline.STAGES` remains an inert order template for isolated callers. The running
consumer explicitly uses `configured_stages`; its claim-bound publisher factory is
`ValidatedRevisionPublisher`. No global publisher instance is reused between jobs.

## P12 adapter and recording clock

[`StoredSummarySource`](../worker/src/recallcam_worker/index_sources.py) reads only
committed P06/P09/P11 outputs of this job and checks exact caption/skip coverage
against the final chunks and selections. It passes the saved
`Video.recording_timezone` to P12. P14 reads that same field. In the current deployment
this is `Africa/Tunis`, as selected when recording metadata is entered. No new
timezone setting, conversion feature or upstream handoff is required.

The summary HTTP client uses the captured processing model. Router failover may
change credentials/projects, but the processing adapter only admits routes with
that same model ID. Online chat routing remains unchanged. If `LLM_MODEL_ID` is
blank and all configured valid routes name one model, snapshot capture selects that
model. Otherwise set `LLM_MODEL_ID` explicitly; ambiguous routing cannot supply a
processing identity. Router cooldown resources close after the summary stage.

## Configuration required before trying a video

Follow [Processing configuration](Processing_Configuration.md). Compose and
`.env.example` select the tracked
[`processing.baseline.json`](../configs/processing.baseline.json) by default; private
`.env` keeps URLs, credentials, devices and local paths. The shared profile supplies
model pins, embedding spaces and policy; deployment artifacts must still be available.

1. Use the tracked shared baseline, or copy
   [processing.example.json](../configs/processing.example.json) to a descriptive
   tracked or ignored local profile and replace all example values for an agreed
   experiment. Keep `caption.v3` and `summary.v0.1`.
2. Place the real detector file in the worker's `CV_WEIGHTS_DIR` and pin its SHA-256
   in `cv_model.model_version` (`sha256:<64 hex>`). The file name alone is not a pin.
   In Compose the default directory is `/home/app/.cache/recallcam/cv` in the model
   cache volume. CV never downloads unpinned weights during processing.
3. Use actual Hugging Face commit revisions for the existing SigLIP/E5 adapters.
   Their first load can populate the persistent model cache; offline deployments
   must provision these pinned artifacts first. Keep query encoders compatible
   with the exact indexed spaces. Indexing itself does not deploy those optional
   query encoder/grounding HTTP services.
4. Compose defaults `PROCESSING_CONFIG_PATH` to
   `/app/configs/processing.baseline.json`; set it explicitly only for an alternate
   profile. Keep configured VLM and summary LLM routes reachable, and approve
   an external provider only for footage whose policy allows it. Recreate backend
   and worker after environment changes; rebuild the worker if its existing image
   lacks the CV/embedding dependencies.
5. Save a camera configuration, upload a short recording with its real start time
   and `Africa/Tunis`, then explicitly choose Process. For an already queued,
   incomplete **unstarted** job, use **Resolve settings**. This can make it runnable
   immediately; it is not a dry run. A configuration-pending FIFO head holds later
   jobs under the existing ordering policy.

No new environment keys or migrations are introduced. Missing profiles/camera
snapshots leave jobs waiting with zero attempts. A configured profile is a readiness
snapshot, not proof that weights, services or an index are healthy; runtime failures
fail the appropriate stage and retain committed progress for explicit retry.

## Publication, failure and deletion

Every production stage uploads through `FencedStorage`. P13 inventories index
destinations before writing through `FencedIndex`. Checkpoints and database writes
retain the existing claim/lease/source checks. Partial stage progress resumes from
the last committed batch; completed stages are skipped. P12 additionally checks its
stored summary IDs and last manifest against its resume checkpoint.

P14 always revalidates current stored state. P15 uses the admitted claim in the same
PostgreSQL transaction as final-stage, job and attempt success. An incomplete or
invalid revision stays unpublished. A failed replacement keeps the previous valid
revision searchable. Successful replacement schedules the prior revision's cleanup;
manual deletion and retention use the existing worker cleanup/fence path.

## Disposable lifecycle checks

29 Dec 2026 · The full local gate passed with 1,803 Python tests, 3 skipped,
13 frontend tests, schema checks, typecheck, production build and stack cleanup.
All three lifecycle cases passed.

Run `python scripts/check.py full` from the root. The runner provides the
disposable stack flag, test database and Redis URL for the
[lifecycle suite](../tests/test_indexing_lifecycle.py). Keep this flag out of
personal deployments. The suite uses random schemas, Redis keys, recording IDs
and Qdrant collections.

- **P02** · Two concurrent authenticated Process requests return one job.
  The [outbox regression](../tests/test_indexing_outbox.py) covers alternate
  Redis encodings, incorrect ordering and missing entries.
- **P03** · A child process runs the consumer, commits batch zero and pauses
  inside the next transaction. Termination rolls back that write. The test
  clears its queue key, checks the live lease still excludes a second worker,
  expires the lease explicitly and reconciles. The restarted consumer resumes
  batch one, preserves the next job's place and publishes on attempt two.
- **P15** · An administrator requests replacement. A stage failure leaves the
  prior pointer available. Retry publishes the same replacement revision.
  Cleanup removes the old artifact and old visual, caption, summary and BM25
  points, preserving the new revision and the original MP4 byte for byte.
  Separate cases use authenticated DELETE and an enabled retention policy.
  Both revoke visibility before physical purge and verify the audit reason.

FastAPI runs in process. PostgreSQL, Redis, S3-compatible storage, Qdrant and
the generated FFmpeg clip are real. The profile, camera data, stage outputs
and P14 receipt are fixtures. These tests do not exercise the browser, external
inference, provider outages or a production library.

## Manual acceptance and verification limits

The database receipt confirms a successful real recording through all seven stages,
with every P14 validation check true and the publication pointer matching the revision.
Mohamed Elgheith also reports successful questions through the chat. This is a scoped
manual result, not a benchmark, multilingual evaluation or failure-recovery acceptance.
See [the exact recording/job and release checks](Team_Testing.md).

User checks: observe a short real recording move through all seven stages; confirm
saved tracks/events, caption/static coverage, summaries and actual Qdrant entries;
confirm success makes it searchable through the existing catalogue; exercise a
service failure and retry, worker interruption, replacement and deletion. A heartbeat,
queue delivery or successful HTTP caption alone cannot establish this full flow.

The successful run and current verification limits are recorded in [Team testing](Team_Testing.md). Earlier failures are preserved in [troubleshooting history](Processing_Troubleshooting_History.md).

Retrieval accuracy, real-model grounding, representative dataset evaluation and
performance targets remain separate acceptance work.
