# P02 processing queue

An administrator selects **Process** in the recording library or on a recording's detail page. The recording remains playable. Open **Processing queue** to see the waiting order. Upload, playback conversion and indexing are separate requests.

**Current boundary** — P02 ends at Redis dispatch. The [P03 consumer](Worker_Orchestration.md) reports readiness separately; the [production runtime](Full_Processing_Pipeline.md) now registers all real stages and the publisher, while incomplete captured configurations leave jobs waiting. The Playback indicator only reports the media worker. A queue entry does not make a recording searchable.

## API

All five [routes](../backend/src/recallcam_backend/routes/jobs.py) require `jobs:manage`. The API checks a JWT and the user's current role. The [read models](../shared/src/recallcam_shared/contracts/indexing_jobs.py) expose recording metadata and a short-lived thumbnail link without storage credentials or private object keys.

| Method and route | Behavior |
| --- | --- |
| `POST /api/jobs/{job_id}/configuration` | Explicitly resolve incomplete settings for an unstarted waiting job; preserve geometry and FIFO order. See [configuration policy](Processing_Configuration.md). |
| `POST /api/videos/{video_id}/process` | Return HTTP 202 with the newly registered job or the existing active job for that video. |
| `GET /api/jobs` | Paginate with `page`, `page_size` and optional `status`. Includes indexing consumer status. Running jobs come first, then waiting jobs in enqueue order, then recent terminal jobs. |
| `GET /api/jobs/{job_id}` | Read one job, including current stage progress when available. |
| `POST /api/jobs/{job_id}/retry` | Requeue the latest failed job at the back of the line. Preserve its ID, attempt history and checkpoints. A repeated request for the same active job is safe. |

The [queue page](../front/src/app/queue/page.tsx) polls five seconds after each response. Position includes all waiting jobs, even when the status filter hides some. Progress and attempts describe execution, so publishing a request does not increment them.

## Persistence and worker recovery

1. [Registration](../backend/src/recallcam_backend/services/indexing_jobs.py) locks the video, checks upload and timeline metadata, and checks the original object's size using S3 HEAD. On an existing active job it returns that job without repeating the storage check.
2. One PostgreSQL transaction writes the job, seven pending stage rows, an outbox record and an audit event. A partial unique index prevents duplicate active jobs. The request snapshot hashes the P01 defaults, configured model IDs and device preferences. It includes no credentials. When the recording's camera has saved lines and zones, the snapshot captures the latest version as its exact P01 `camera_configuration` record ([P07](Camera_Lines_and_Zones.md)); otherwise "camera configuration revision" stays pending. Effective model versions must still be bound before execution.
3. The [worker outbox](../worker/src/recallcam_worker/indexing_outbox.py) publishes a [P01 QueueMessage](Processing_Contracts.md) to the Redis sorted set `recallcam:indexing:waiting`. Its score is the PostgreSQL enqueue order. The member contains only the job UUID and record versions. The RQ playback consumer never takes work from this set.
4. A confirmed Redis write moves a job from `pending_publication` to `queued`. Duplicate deliveries reuse the same member. The worker retries pending requests and repairs missing or incorrectly scored members in bounded pages. The worker also removes alternate serializations and obsolete producer versions of a waiting reference. Only the exact outbox member can be admitted. Cleanup rechecks the job under lock before removal so a concurrent retry keeps its valid entry. A delayed acknowledgement cannot overwrite a running or terminal status.
5. Both retention and manual deletion invalidate active jobs under the video lock. Purging a recording cascades to its queue records. The worker removes stale Redis references. The consumer rechecks durable state and the active claim before committing any output.

## Verification

29 Dec 2026 · The [Redis regression](../tests/test_indexing_outbox.py) reproduced a blocked FIFO head. A second JSON encoding and an obsolete producer version both survived the old scan because they referenced a waiting job. Reconciliation now restores the original two-job order, including a wrong score and a missing member. All eight outbox tests passed against disposable PostgreSQL and Redis. See [combined lifecycle checks](Full_Processing_Pipeline.md#disposable-lifecycle-checks) for concurrent Process and Retry coverage.

Apply [migration 0005](../migrations/versions/0005_indexing_jobs.py) before starting the new API and worker. The normal `docker compose up --build -d` runs the migration service. The existing Redis and database settings are sufficient.

For the integration suite use a disposable, empty PostgreSQL database and a disposable Redis instance. Set `DATABASE_URL` to the test database for `python -m alembic upgrade head`. Set `RECALLCAM_TEST_DATABASE_URL` to that same SQLAlchemy URL with the `postgresql+psycopg` driver and `RECALLCAM_TEST_REDIS_URL` to the test Redis URL. Run `python -m pytest -q`. Integration cases skip when these test variables are absent.

On 17 December 2026 the migration upgraded, rolled back one revision and upgraded again on temporary PostgreSQL 16.2. Alembic found no schema drift. The [API checks](../tests/test_indexing_api.py) use synthetic users and recording metadata with mocked object storage. [Dispatch checks](../tests/test_indexing_outbox.py) cover retries, duplicate delivery, cleanup and a Redis 8.10.2 round trip. Live inference, indexing execution and real footage were outside these checks.

The Next.js typecheck and production build passed. A headless Chrome check using synthetic API responses covered the administrator's Process action, the queue link, automatic refresh, waiting position, mobile viewport width and denial of direct queue access for an operator. The full Compose stack and SILO were not started.

## Processing settings

The queue shows `configuration_ready`, human-readable `configuration_pending` reasons and `configuration_profile`. Administrators can resolve an incomplete unstarted waiting job through **Resolve settings**, with a confirmation toast from the API result. Raw configuration, endpoints and credentials are not exposed. This is independent of the consumer and publication gates; a configured job may still be waiting for stages.
