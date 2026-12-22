# RecallCam development guide

Start with [Feature status](Feature_Status.md) for current progress, missing handoffs and what can start. The scaffold and verification notes below describe individual changes at the time they were made.

## Scope of the initial scaffold

The repository has separate `front/`, `backend/` and `worker/` folders, plus `shared/` Python contracts/configuration. Compose packages all application/infrastructure services; only LLM/VLM serving stays native/external. One Python image installs backend, worker and shared packages. Addresses and device preferences are configuration across development platforms; see [Containers](Containers.md).

Implemented foundations:

- Next.js/TypeScript pages and a browser-to-backend liveness check.
- FastAPI process-liveness route and an explicit HTTP 501 query placeholder.
- A seven-stage sequential runner with a [configured production runtime](Full_Processing_Pipeline.md).
- A PostgreSQL checkpoint adapter and worker-only lease recovery.
- Shared typed environment settings and an initial execution context.
- Compose infrastructure with persistent PostgreSQL, Redis, Qdrant, and SILO volumes.
- A repeatable private S3 bucket initialization service.
- Full development Compose services, source mounts, one-shot migrations and a frontend API proxy. The initial standby has since been extended with the explicitly requested playback-only RQ consumer.

The next application slice adds login/JWT signing and validation, separate authentication/role middleware, fixed permissions, administrator-created users, account/password changes, camera metadata management, administrative audit, SQLAlchemy/psycopg persistence and an initial Alembic migration. These features connect frontend routes to backend APIs; they have not been tested at the user's request. See [Authentication and administration](Authentication_and_Admin.md) and [UI system](../DESIGN.md).

The [recording-library slice](Recording_Library.md) now adds uploads/library/playback, videos/artifacts migration 0002, audit names and header backend/worker presence. [Playback preparation](Playback_Preparation.md) adds migration 0003, explicit administrator conversion requests, a playback-only RQ consumer and durable outbox/recovery.

[Recording retention](Recording_Retention.md) adds migration 0004, administrator policy/preview endpoints and a worker-only sweep. Automatic deletion defaults to off; verification is manual.

Line/zone configuration and [effective processing snapshots](Processing_Configuration.md) are available. Full stage registration/publication is now implemented in source. Real artifact/profile provisioning, live indexing, retrieval-service deployment and end-to-end acceptance remain pending. See [Feature status](Feature_Status.md) for the retrieval modules available with fixtures. Placeholder pages and TODO handlers must not be represented as working product features.

## Sources of requirements and choices

The [cahier des charges](RecallCam_Cahier_des_Charges.md) remains unchanged and authoritative. [Architecture](Architecture.md) and [Sequential pipeline](Sequential_Pipeline.md) record supplemental decisions. Deployment changes do not remove any evaluation or feature requirements.

[PostgreSQL application design](PostgreSQL_App_Design.md) records the agreed stateless JWT, fixed-role permissions and explicit upload-then-Process workflow, with application tables and queue/status views. Its users/cameras/administrative-audit subset now has an implementation and migration; uploads/library and playback-preparation jobs are now implemented; [P02 dispatch](Indexing_Queue.md) adds migration 0005. [P03 orchestration](Worker_Orchestration.md) uses these tables.

The source specification names MinIO among recommended tools. For this scaffold, choose [SILO](https://silo.pgsty.com/download/) as the S3-compatible object-storage deployment. [MinIO's community repository](https://github.com/minio/minio) is archived and no longer maintained; its existing source remains AGPL-licensed. This is a maintained deployment substitution behind an S3 interface, not an edit to the original requirements.

Image versions and credentials/ports are documented in the root `.env.example`. SILO server compatibility variables retain their `MINIO_*` names; use provider-neutral `S3_*` application settings. The selected SILO release is `RELEASE.2026-10-18T00-00-00Z`.

## Setup and daily commands

Follow the [root README](../README.md): `docker compose up --build -d` starts application and infrastructure. Stop native frontend/backend servers if they hold the published ports. Inspect the worker with `docker compose exec worker python -m recallcam_worker --show-pipeline`; Compose uses `--media` for explicit playback preparation; the production indexing consumer uses all seven real handlers and waits for complete captured configuration.

Run Compose commands from the repository root. Root `.env` supplies selected environment settings; frontend does not receive backend/model secrets and does not mount `front/.env.local`. Browser calls use the frontend origin and its server-side backend proxy. Backend/worker share `/app/data` scratch storage and a cache volume; object data remains in its separate persistent storage volume. Host `.venv`, `node_modules` and `.next` are excluded from image contexts.

Default exposed infrastructure ports bind to `127.0.0.1`. Remote teammates can run their own stack or configure a deliberately reachable shared deployment. There is no assumption that every teammate uses one developer's machine. Model services remain outside the API/worker and are reached over HTTP.

## Implementing modules

Add stage work behind `worker/src/recallcam_worker/stages/`. Each stage runs across the current video before the next stage starts. Save and validate outputs before returning successfully. Use the [batch writer](Worker_Orchestration.md#connecting-a-stage) for durable progress and restart.

Place online agent and retrieval work under `backend/src/recallcam_backend/query/`. Tool functions expose typed application operations; model calls use HTTP adapters in `shared/`, and model weights must not be loaded by the API or worker. A provider URL alone is not sufficient if its protocol differs from the selected adapter.

The draft `configs/pipeline.yaml` records policy choices; execution consumes the captured JSON [processing profile](Processing_Configuration.md), not that YAML. Use the [P01 contracts and fixtures](Processing_Contracts.md) for processing records. The effective configuration snapshot travels with a revision so a future worker can reject stale checkpoints. The contract suite runs without a database, model server or footage.

## Dependency maintenance

`pyproject.toml` declares the Python project and tools. Rebuild the lockfile in a disposable Python service instance with the repository mounted, or a supported local development environment with pip-tools:

```sh
python -m pip install "pip-tools>=7.5,<8"
python -m piptools compile --extra dev --output-file requirements-dev.lock pyproject.toml
```

Install with the lockfile, then install the repository editable with `--no-deps`. Front uses npm with `package-lock.json`; use `npm ci` for repeatable installs. Keep declarations and locks in the same change. Do not commit `.venv`, `node_modules`, generated media, local credentials, downloaded weights, or infrastructure data.

The worker's additional CPU CV/embedding runtime uses a separate supplemental lock constrained
by the existing app lock. Resolve it with Python 3.12 in Linux, using pip-tools 7.5.3:

```sh
python -m piptools compile --allow-unsafe --output-file requirements-worker.lock requirements-worker.in
```

For a Docker-only regeneration, run that command in `python:3.12-slim-bookworm` with
the repository mounted as its working directory after installing `pip-tools==7.5.3`.
Regenerate the worker lock after an app lock update and verify both targets. The
input includes the embedding and perception constraints plus the official CPU index, constraining shared
dependencies to `requirements-dev.lock`. Keep it aligned with both `embeddings` and `perception` extras;
the offline worker check verifies that every declared extra requirement is installed.
`--allow-unsafe` retains the setuptools runtime dependency required by PyTorch.
No model weights belong in the lock
or build context. Build and start using [the container guide](Containers.md).

Dockerfiles perform locked installs and editable Python installation. Rebuild images after dependency/lockfile changes with `docker compose up --build -d`. Dependency declarations are not mounted over stale image-installed packages. Source/config mounts handle ordinary code changes; restart worker after changing imported code.

## Verification

The README lists the exact Python test, lint, format, frontend typecheck/build, and Compose validation commands. Scaffold tests check stage ordering, stop-on-failure behavior, checkpoint revision isolation, explicit TODO failures, endpoint configuration, and honest API responses. These are not model-quality or indexing-throughput measurements.

Docker Compose can validate syntax without a running engine. Actual infrastructure verification additionally checks PostgreSQL/Redis health, Qdrant readiness, SILO readiness, and successful bucket initialization. Do not infer that the services run solely because `docker compose config` succeeds.

The initial scaffold is verified locally on macOS ARM64; Windows/AMD64 should be verified by the team as development proceeds. No real video or licensed dataset needs to be uploaded to check this scaffold.

Initial-scaffold verification recorded on 2026-10-20, before authentication/admin changes: seven Python tests passed; Ruff and Black checks passed; frontend TypeScript checking and production build passed; the editable Python packages imported outside the repository; worker stage inspection printed the specified order; Compose configuration validated; PostgreSQL and Redis were healthy; Qdrant and SILO readiness returned HTTP 200; bucket initialization exited successfully; and a temporary S3 object completed a write/read/delete round trip. Those results apply only to that earlier scaffold. No real indexing or model-quality result is claimed by these checks.

The subsequent authentication/admin change deliberately did not run automated tests, lint/type checks, a frontend build, HTTP requests or browser checks because the user requested to test personally. Dependencies were installed and the first users/cameras/audit migration was applied to the local PostgreSQL database as setup; no account was seeded. Setup exposed and corrected dotenv parsing for the fixed `INDEXING_CONCURRENCY=1` policy. Existing scaffold tests may need authentication-aware updates; no new passing-test claim is made.

The later full-container development packaging was not built, launched, config-validated or tested, also at the user's request. Earlier host results do not validate these Docker images. The source specification remains unchanged.

The later UI redesign follows the web-semantique visual reference, updates the shared shell and all existing screens, and adds a real active-camera preview to the overview using the existing camera API. The [UI system](../DESIGN.md) and [frontend instructions](../front/AGENTS.md) document it. Source editing and formatting were performed; no tests, build, typecheck, HTTP requests or browser checks were run. Earlier scaffold verification does not validate the redesigned interface.

The recording-library/status slice was source-edited/formatted and its dependency lock regenerated; no tests, lint/type checks, builds or live application requests were run. The user attempted startup; migrate logs exposed an ORM argument error, which was corrected in source. No successful migration or functional verification is claimed. User-run migration 0002 and stack rebuild are required before trying the new pages.

The later explicit playback-preparation slice adds the RQ/JSON consumer and PostgreSQL media-job outbox/recovery, migration 0003, shared media helpers and the complete player request/status/retry UI. See [Playback preparation](Playback_Preparation.md). Dependency resolution/upstream API inspection and source formatting were performed; no tests, lint/type checks, image build, migration, FFmpeg execution or live checks were run. This does not implement AI indexing.

## Automated verification

[P04 local validation](CI_and_Deployment.md) runs whole-project formatting, contract, database integration, frontend build and full Compose checks through `python scripts/check.py`. Agents run it before completing a code feature and after integrating new main changes. Hosted Actions is manual-only and deferred. Existing long messages were wrapped and three files reformatted to enable the whole-project quality checks without suppressions.

## Publication catalogue migration

[P15](Index_Publication.md) introduces migration 0008 for staged revision records and publication pointers. Coordinate subsequent migrations after this head. The PostgreSQL catalogue loader is available to R04/R09, with live publication and actual search still pending validation and index handoffs.


## Environment coverage

On 20 December 2026 every declared Settings field and Compose input has a documented
key in `.env.example`. Keep that coverage when adding a feature. The example is the
configuration for implemented code, not a promise that all future-feature settings
are finalized. Effective P01 model versions, prompt versions and processing policies
must also be captured in each job snapshot. Add future P13/RTSP settings with their
implementation rather than inventing unused environment keys. Personal `.env` is
ignored; synchronize missing keys without replacing existing secrets or model choices.


Remaining configuration decisions follow their feature owners: P03/P08 wiring still
needs CV weight locations and complete immutable effective model versions/settings;
P13 has configured index/encoder adapters; actual model artifacts and compatible spaces must be provisioned. P16 needs its RTSP sources and scheduling,
and R14 its standing-query policy. Some settings belong in versioned job or database
records rather than environment variables. An up-to-date `.env` does not unlock those
unimplemented integrations.

### Processing profiles

Use the tracked [shared baseline](../configs/processing.baseline.json), selected by Compose and `.env.example` through `PROCESSING_CONFIG_PATH=/app/configs/processing.baseline.json`. Model identities, versions, spaces and sampling are team choices; credentials, URLs, devices and filesystem paths remain private deployment settings. Alternate secret-free profiles can be committed. An explicitly blank path still pauses configuration readiness. See [effective configuration](Processing_Configuration.md); weights are not downloaded by committing a profile. Never copy credentials or local profiles into committed files.


## Full processing integration

[Production assembly](Full_Processing_Pipeline.md) connects the seven real factories,
the P12 stored-input/HTTP adapter and per-claim P15 publication. It retains original
footage, explicit enqueueing, FIFO, stage checkpoints and deletion fences. Summary
and validation windows both use `Video.recording_timezone` (`Africa/Tunis` locally).
No new migration or environment variable is required. The shared baseline supplies
model pins and policy; private deployment settings and model artifacts remain
required before real processing.

The shared baseline from `origin/main` is merged on
`feat/p03-full-processing-pipeline`, and the Compose worker and backend were rebuilt
and recreated from that branch on 21 December 2026. The full local gate and live
recording acceptance are left to the user's testing; see
[Full processing integration](Full_Processing_Pipeline.md).


## Consolidated team-testing release

[Team testing](Team_Testing.md) records the real successful job/publication receipt,
user-reported chat questions and the latest verification result. The newer conversation
layout, manual model health and caption fixes are reconciled in one release branch.
HTTP model IDs/versions and endpoints are environment inputs; their concrete provenance
is captured per job. `.env.example` is committed, private `.env` and cached weights are
not. Shared Impeccable source/provenance is tracked without hooks or delegation.

## Temporal grounding serving

See [the grounding guide](Temporal_Grounding_Service.md) for startup, environment
keys, private frame transport and cache-only defaults. Existing locked dependencies
are reused; no migration or public processing/answer contract change is introduced.

## Online query encoders

The [query encoder services](Query_Embedding_Services.md) use the existing locked
CPU runtime, outside the application backend. Build/start the two services with
Compose; recreate backend after `.env` changes. Cached-model checks are separate
from the model-free local validation gate. No new Python dependency or migration
is introduced.

## R14 watch-rule implementation

[Standing queries](Standing_Queries.md) adds migration 0015, owner-scoped management,
worker-only evaluation/delivery and an unread notification experience. The full local
gate passed with 1,375 Python tests, 3 skipped and 10 frontend tests; all builds and
isolated cleanup passed. No graphical checks or real model/SMTP requests were made.
Both deployment flags remain off until the documented activation/configuration steps.
