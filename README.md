# RecallCam

Video search and investigation with timestamped evidence. Docker Compose runs the frontend, backend, worker and infrastructure. Only LLM/VLM inference servers run natively or at another configured HTTP endpoint.

The application currently implements login, fixed-role permissions, administrator-created accounts, camera metadata, private recording uploads/library/playback, opt-in retention and administrative audit with readable names. Administrators can explicitly [queue a recording](docs/Indexing_Queue.md) after upload. The worker publishes indexing requests to Redis, reports [indexing readiness](docs/Worker_Orchestration.md), handles playback preparation and runs retention sweeps. The connected pipeline has processed and published one real HallWide recording; see the scoped [team-testing receipt](docs/Team_Testing.md). [Investigate](docs/Investigation_Runtime.md) uses the configured LLM and authorized published data, including explicit no-index responses. [Query encoder services](docs/Query_Embedding_Services.md) supply semantic search; the baseline grounding HTTP service is integrated, while real grounding and broader quality acceptance remain.

## Project structure

```text
front/       Next.js, TypeScript, Tailwind/shadcn UI, frontend Dockerfile
backend/     FastAPI application and query/RAG modules
worker/      Playback conversion, retention sweep, sequential AI processing and index publication
shared/      Shared Python settings, contracts and database adapters
configs/     Versioned processing policy and prompt location
migrations/  Alembic application database migrations
tests/       Existing scaffold checks
docs/        Requirements, architecture and development guides
Dockerfile   Python app and worker targets, with shared application layers
compose.yaml Full development stack; native LLM/VLM remain outside Docker
```

## RTSP camera simulator

To replay one or more videos as a camera, run `python scripts/camera_simulator.py`
on your desktop. [Setup and usage](docs/Camera_Simulator.md) cover FFmpeg, the
camera picker and MediaMTX recording in two-minute segments. In the web app, open **Workspace → Camera archive**
to review each camera day. Processing is manual.

## Requirements and configuration

For a small shared development dataset, the [MEVID sample download guide](configs/footage/mevid-sample/README.md)
provides 50 full-scene clips from five cameras (4.284 GB). Run
`python3 scripts/download_mevid.py --workers 3` from this repository; use `--dry-run`
to check sizes first. Downloads are grouped by camera under ignored `data/footage/`
and never automatically uploaded or processed.

Install a Docker engine with Docker Compose. Host Node.js and Python environments are not required for the Compose workflow. Base images select the host's supported architecture; no Mac/Windows application branches are used.

Copy `.env.example` to `.env` at the repository root. On macOS/Linux use `cp .env.example .env`; on PowerShell use `Copy-Item .env.example .env`. Do not overwrite an existing personal `.env`.

Set a private `JWT_SIGNING_KEY` of at least 32 random bytes. A fresh checkout can generate one without installing Python on the host:

```sh
docker run --rm python:3.12-slim-bookworm python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Copy the result into the private `.env`; the example deliberately has no usable signing key. The existing local environment already has a generated key. Its service URLs were updated for container routing while credentials/model choices and remote endpoints were preserved.

Internal URLs use Compose service names: `postgres`, `redis`, `qdrant`, `object-storage`. Native model URLs use `host.docker.internal` and the actual serving port, or another reachable host/provider address. Model IDs, API styles, credentials, timeouts and device choices remain configurable. See [Containers](docs/Containers.md) for networking and native model access. [Processing profiles](docs/Processing_Configuration.md) capture versioned job settings; Compose selects the tracked `configs/processing.baseline.json` by default; URLs, credentials, devices and paths remain in private `.env`. An explicitly blank `PROCESSING_CONFIG_PATH` leaves incomplete jobs pending. Selecting a profile does not download weights or bypass processing readiness.

## Start the application

Stop previously started native `npm run dev` and Uvicorn processes if they occupy ports 3000/8000. From the repository root:

```sh
docker compose up --build -d
docker compose logs -f backend worker front
```

Compose waits for PostgreSQL, runs the `migrate` service, then starts the application. The private S3 bucket is created by `storage-init`. Both initialization containers normally finish successfully and exit.

| Service                              | Default host address                              |
| ------------------------------------ | ------------------------------------------------- |
| Frontend                             | `http://localhost:3000/login`                     |
| Backend / OpenAPI                    | `http://localhost:8000/docs`                      |
| PostgreSQL                           | `127.0.0.1:5432`                                  |
| Redis                                | `127.0.0.1:6379`                                  |
| Qdrant dashboard                     | `http://localhost:6333/dashboard`                 |
| S3-compatible storage / SILO console | `http://localhost:9000` / `http://localhost:9001` |

The frontend proxies `/api/*` and `/health/live` to `backend:8000`. Private playback/thumbnail links use the separate browser-reachable `S3_PUBLIC_ENDPOINT_URL`, normally `http://localhost:9000`; update it when the storage port or deployment host changes. Browser requests stay on the frontend origin, so Docker-only names never become browser API addresses. Root `.env` configures Compose; `front/.env.local` is not copied or mounted into the frontend container. Only selected frontend settings enter that service.

## Create the first administrator

With the backend running:

```sh
docker compose exec backend python -m recallcam_backend.cli create-admin --email you@example.com --display-name "Your name"
```

Use your chosen account email and enter a password at the hidden prompts. Bootstrap works only for an empty user table; there is no seeded/default password. Existing accounts and data remain in their persistent volumes. Later accounts are created through the administrator's Users page.

See [Authentication and administration](docs/Authentication_and_Admin.md) for roles, password behavior and API surfaces.

## Development and maintenance

Application source and configuration directories are bind-mounted. Next.js and Uvicorn reload frontend/backend code. Host `.venv`, `node_modules`, `.next` and credentials are excluded from image contexts. Dependencies stay inside their images; changing a dependency declaration/lockfile requires rebuilding:

```sh
docker compose up --build -d
docker compose restart worker
docker compose exec worker python -m recallcam_worker --show-pipeline
```

For newly added dependencies and migrations, run `docker compose build`, then `docker compose run --rm migrate`, then `docker compose up -d`. For a migration without dependency changes, apply it with `docker compose run --rm migrate`. Backend startup itself does not create tables. After changing `.env` values, recreate the affected services with `docker compose up -d`; a plain restart does not reload container environment variables.

Named volumes retain PostgreSQL, Redis, Qdrant, object storage, shared scratch data and future local model caches. `docker compose stop` stops services; `docker compose down` removes containers/network and retains data. Adding `-v` deletes named volumes and their stored data.

Current images are development images with reload and bind mounts. A production deployment needs a separate immutable build configuration. Linux containers on a Mac do not expose the host's MPS accelerator; CV/embedding device selection must reflect the container environment. LLM/VLM inference remains native through HTTP.

## Verification commands

For the person performing verification:

```sh
docker compose exec backend python -m pytest
docker compose exec backend python -m ruff check backend worker shared tests
docker compose exec backend python -m black --check backend worker shared tests
docker compose exec front npm run typecheck
docker compose run --rm --no-deps -e NODE_ENV=production front npm run build
docker compose config --quiet
```

Use a disposable frontend container for production-build checks to avoid conflicting with the running development server. Formatting commands are `docker compose exec front npm run format` and `docker compose exec backend python -m black backend worker shared tests`. Bind-mounted files edited from Linux containers must be writable by the container user; the team can format with its host editor instead.

At the user's request, this containerization change was not built, started or tested. Earlier scaffold/authentication setup results do not validate these container images. No real indexing/model-quality result is claimed.

During development, run `python scripts/check.py front`, `backend` or `worker` for the affected service.
Combine scopes in one command, for example `python scripts/check.py backend worker`.
Use `python scripts/check.py full` for shared changes and before merging. [Scope details](docs/CI_and_Deployment.md#choose-a-scope-during-development)

Before completing a code feature, run `python scripts/check.py` from the repository root with Docker running. It builds and tests an isolated stack, then removes its temporary data. See [local validation](docs/CI_and_Deployment.md) for platform commands and scope. GitHub Actions is deferred.

## Read before implementation

- [Agent instructions](AGENTS.md) and [one-command context lookups](docs/Agent_Context.md)
- [Processing queue and migration 0005](docs/Indexing_Queue.md)
- [Feature branch and merge workflow](docs/Feature_Branches.md)
- [Feature status, available work and missing handoffs](docs/Feature_Status.md)
- [P01 processing contracts, JSON Schema and synthetic fixtures](docs/Processing_Contracts.md)
- [Team work split, ownership and starting dependencies](docs/Team_Work_Split.md)
- [Cahier des charges](docs/RecallCam_Cahier_des_Charges.md)
- [Architecture](docs/Architecture.md)
- [Sequential pipeline](docs/Sequential_Pipeline.md)
- [PostgreSQL application design](docs/PostgreSQL_App_Design.md)
- [Authentication and administration](docs/Authentication_and_Admin.md)
- [Recording library and status indicators](docs/Recording_Library.md)
- [Container guide](docs/Containers.md)
- [Product context](PRODUCT.md) and [UI system](DESIGN.md)
- [Development guide](docs/Development.md)

The supplemental documents and container packaging do not reduce the specification's required features, evaluation or privacy/data-handling requirements.

The existing worker uses its own `worker` Docker target and `WORKER_IMAGE`, with locked
CPU embedding dependencies for P10. Backend and migrations use the lighter `app` target.
The worker retains the same service name, media mode and persistent cache; no indexing
stage is enabled by this packaging. See [runtime setup and checks](docs/Containers.md#source-dependencies-and-data).

The recording-library/status change adds migration 0002 and locked boto3/Redis dependencies. FFmpeg/FFprobe are provided by the Python image. The header shows live API/worker presence; a connected standby worker does not process videos. [Library implementation and limitations](docs/Recording_Library.md). This slice was not built or functionally tested; the user performs verification.

The later [explicit playback preparation](docs/Playback_Preparation.md) adds migration 0003 and the locked RQ dependency. A decoding error offers administrators Prepare playback; the worker creates a private H.264 MP4 viewing artifact while retaining the original. Uploads never enqueue conversion or indexing automatically. Rebuild the shared Python image when adding these dependencies.

[Recording retention](docs/Recording_Retention.md) adds migration 0004, a read-only expiry preview and worker-only automatic deletion. The policy is off by default. Apply with `docker compose run --rm migrate`, then recreate with `docker compose up -d --force-recreate backend worker`. AI indexing remains unavailable.

[P11 standalone captioning](docs/VLM_Captions.md) provides native LM Studio and OpenAI-compatible image requests plus evidence-linked caption logic. The shared baseline uses `gemini-3.5-flash-lite` through Gemini's OpenAI-compatible endpoint; LM Studio (`qwen/qwen3-vl-4b`) remains supported as an alternative. Full-flow live acceptance remains pending.

[P15 publication foundation](docs/Index_Publication.md) adds migration 0008 and a PostgreSQL catalogue for retrieval. Process creates staged metadata. Live publication remains disabled pending P14 validation of actual indexes.

[R10 clip inspection](docs/Clip_Inspection.md) reuses the HTTP VLM adapter for bounded
query-time observations, with a [private-original frame source](docs/Private_Frame_Loading.md)
that checks publication/access, integrity and timestamps. Live retrieval/wiring remains
pending; this does not enable the investigation route.

[P17 processing measurements](docs/Processing_Metrics.md) log attempt/stage timing,
resume-aware committed throughput and sampled worker RSS for admitted indexing jobs.
The [System Health dashboard](docs/System_Health.md) adds administrator Overview shortcuts,
worker-collected container resources and service checks, and durable queue/stage views.

[P04 CV runtime packaging](docs/Containers.md#cv-runtime-verification) extends the worker
image with the official headless Ultralytics distribution and CPU torchvision. The
local runtime check exercises P08 with random weights offline alongside SigLIP; live
stage registration remains pending. Rebuild the worker after updating dependency locks.

Administrators can inspect [durable processing-attempt history](docs/Processing_Metrics.md#durable-attempt-history) in System Health after migration 0013. Waiting indexing jobs create no reports; real performance evaluation remains pending.

[P15 index cleanup](docs/Index_Cleanup.md) adds worker-owned retirement/deletion of
registered search entries and revision artifacts (migration 0014). Indexed deletion
can return 202 while cleanup finishes; unindexed deletion keeps its 204 response.


[Full processing wiring](docs/Full_Processing_Pipeline.md) now connects the seven
real worker stages and claim-bound publication. Configure real model artifacts and
the ignored local processing profile before using Process; incomplete jobs remain
queued. This source integration awaits user-run acceptance and the local validation
gate. It introduces no automatic indexing on upload.


## Team testing baseline

See [Team testing](docs/Team_Testing.md) for the successful real recording, restored
conversation interface, manual model checks and acceptance limits. Configure the HTTP
VLM/LLM in `.env` using `.env.example`: endpoint, protocol, model ID, model version and
private key. The implementation requires a vision-capable OpenAI-compatible service,
not a particular model/provider. The shared processing profile captures these resolved
values for each job. Existing successful indexes and captured jobs remain unchanged.

Temporal grounding now has a separate [HTTP service implementation](docs/Temporal_Grounding_Service.md)
using the existing R06 baseline and caller-authorized original frames. See its guide
for the current validation/deployment limits before claiming live grounding readiness.

## Semantic query services

Compose now includes internal `query-text-embeddings` and `query-visual-embeddings`
services using the existing pinned indexing encoders and CPU runtime. Their URLs,
identity checks, cache-only defaults and startup instructions are documented in
[Query embedding services](docs/Query_Embedding_Services.md). Recreate the backend
after updating `.env` so dense retrieval is configured. Grounding remains separate.

[R14 watch rules and notifications](docs/Standing_Queries.md) adds supervisor/admin saved
conditions, worker-only evaluation over new publications, an unread inbox and opt-in TLS
SMTP delivery. Apply migration 0015 and configure the private environment before activation.
