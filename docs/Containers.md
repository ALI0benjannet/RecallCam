# Container development setup

## System Health collection

The worker collects the [System Health dashboard](System_Health.md) snapshot in a
separate thread; the backend serves protected read requests. Configure
`HEALTH_COLLECTION_INTERVAL_SECONDS=10` (5–30) and optionally
`HEALTH_MODEL_PROBES_ENABLED=false` in the root environment. Model discovery is
enabled in Compose by default and uses read-only discovery. Separate LM Studio
Model outcomes now come only from explicit short checks or actual requests; normal telemetry never warms models. See [manual model health](Manual_Model_Health.md). Recreate backend/worker after
environment changes; restart the worker after source changes. The frontend adds
Overview links and a System health menu entry for administrators. There is no new
dependency or migration, host agent, Docker socket mount or host-resource privilege.

## Service boundaries

`compose.yaml` is the full development deployment. It runs `front` (Next.js), `backend` (FastAPI), `worker`, a one-shot `migrate`, PostgreSQL, Redis, Qdrant, SILO and its one-shot `storage-init`. LLM/VLM servers stay native/outside Docker. No application image downloads their weights or launches their inference runtime.

CV/tracking and embeddings belong to worker/application code. The worker image now
packages P08's official headless Ultralytics runtime alongside the P10 CPU embedding
runtime. [CV runtime verification](#cv-runtime-verification) passed the full local
gate on 19 December 2026. Packaging does not register a stage or activate indexing.

The worker starts with `--media`: one RQ SpawnWorker for explicitly requested playback conversion, backed by durable PostgreSQL media jobs and outbox recovery, plus the worker-only [retention sweep](Recording_Retention.md). It also runs the [indexing outbox](Indexing_Queue.md) after migration 0005. The [P03 consumer](Worker_Orchestration.md) reports indexing availability independently and now assembles all seven real handlers and a claim-bound publisher; jobs wait for complete captured configuration. The header identifies media presence as Playback, with a 30-second TTL. Optional `--standby` runs neither conversions nor retention; `--show-pipeline` prints the sequential indexing order without loading models. See [Playback preparation](Playback_Preparation.md) for migration 0003 and conversion recovery. Retention needs migration 0004 and uses the worker-only `RETENTION_SWEEP_INTERVAL_SECONDS` setting.

## Simulated RTSP cameras

The [desktop camera simulator](Camera_Simulator.md) publishes to MediaMTX on
`127.0.0.1:8554` (TCP only). The private `recorder` service handles MediaMTX's
HTTP authorization callback on the Compose network and consumes closed segments
from the shared `camera_spool` volume. Both services run with the application UID.
Rebuild the application image to initialize the spool directory with the correct
owner. Start one recorder per volume. Configure the image, loopback port and
segment target via `MEDIAMTX_IMAGE`, `RTSP_PORT` and `RTSP_SEGMENT_SECONDS`.
Stop MediaMTX before the recorder to flush the active tail. The recorder stores
footage independently of the existing indexing queue. Monitor pending files and
free space during storage outages. Manual processing is still required.

## Configuration and network addresses

Root `.env` supplies explicit Compose environment values. Application containers do not mount the whole `.env`; frontend does not receive database, storage, signing or model secrets. Build contexts exclude `.env*`, host environments/dependencies and caches. Images install locked dependencies; bind mounts preserve the same source across platforms.

| Caller / destination            | Default address                                                        |
| ------------------------------- | ---------------------------------------------------------------------- |
| Browser → frontend              | `http://localhost:3000` (published `FRONT_PORT`)                       |
| Browser → application API       | Same frontend origin, `/api/*`                                         |
| Next.js server → backend        | `http://backend:8000` (`BACKEND_INTERNAL_URL`)                         |
| Backend/worker → PostgreSQL     | `postgres:5432` in `DATABASE_URL`                                      |
| Backend/worker → Redis          | `redis://redis:6379/0`                                                 |
| Backend/worker → Qdrant         | `http://qdrant:6333`                                                   |
| Backend/worker → object storage | `http://object-storage:9000`                                           |
| Backend/worker → native VLM     | `http://host.docker.internal:1234`, or configured serving host/port    |
| Backend/worker → native LLM     | `http://host.docker.internal:1234/v1`, or configured serving host/port |

Inside a container, `localhost` is that container. Published host ports are for host tools; internal URLs use service ports even when published ports change. Compose `extra_hosts` maps the model host with `host-gateway`; see Docker's [host-service connection guide](https://docs.docker.com/desktop/features/networking/networking-how-tos/), [daemon host-gateway documentation](https://docs.docker.com/reference/cli/dockerd/#configure-host-gateway-ip) and [service configuration](https://docs.docker.com/reference/compose-file/services/#extra_hosts).

The native model server must accept connections from Docker's host gateway. Enable the server's appropriate local-network access/bind setting when necessary. Keep its actual port/protocol in `VLM_BASE_URL`/`LLM_BASE_URL`; the two models need not share a service or port. Remote endpoints can use their configured reachable host instead. Playback preparation does not send model requests; the worker records actual VLM request outcomes but no longer schedules idle warm-up. Endpoint flexibility does not override footage licences or privacy rules.

`front/next.config.mjs` uses [Next.js rewrites](https://nextjs.org/docs/app/api-reference/config/next-config-js/rewrites) for `/api/*` and `/health/live`, preserving the paths and bearer header. The browser client defaults to an empty base URL. A deliberate `NEXT_PUBLIC_API_BASE_URL` override can target a browser-reachable API instead, with appropriate CORS origins. `BACKEND_INTERNAL_URL` is server-only configuration. No JWT session or inference moves into the proxy.

Compose publishes ports on loopback by default. Access from another device requires a deliberate bind/host configuration; the same-origin API path then follows the frontend address. Backend OpenAPI remains available on its published port.

## Startup, schema and accounts

From the repository root:

```sh
docker compose up --build -d
docker compose logs -f backend worker front
```

Stop native frontend/backend servers before using their ports. No host `.venv`, `node_modules` or `front/.env.local` is required. Configure root `.env` and its private JWT key first; the [README](../README.md) provides a Docker-only key-generation command.

PostgreSQL's health check gates `migrate`. Successful migration and bucket initialization gate backend/worker startup. Frontend waits for backend liveness. This uses Compose [dependency conditions](https://docs.docker.com/compose/how-tos/startup-order/). Backend health is process liveness, not model availability or proof of indexing readiness. Initialization containers normally complete and exit; a failed initialization blocks dependents.

Compose migration does not seed accounts or reset data. Create the first administrator interactively:

```sh
docker compose exec backend python -m recallcam_backend.cli create-admin --email you@example.com --display-name "Your name"
```

Apply new migrations during development with `docker compose run --rm migrate`. Generate a migration with `docker compose exec backend python -m alembic revision --autogenerate -m "describe change"`, then review its operations. Commands writing bind-mounted files need host permissions appropriate to the container user. Backend startup itself does not create tables.

Existing infrastructure volume names are retained. Do not delete volumes to change deployment mode. Changing PostgreSQL credentials in `.env` does not change the password already stored in an initialized database; coordinate the actual credential change when needed.

## Source, dependencies and data

The root Dockerfile has two service targets. `app` supplies backend and migrations
under `APP_IMAGE`; `worker` supplies the existing worker service under `WORKER_IMAGE`
(default `recallcam-worker:dev`). Keep the two image tags distinct. Both include FFmpeg and locked application/developer
dependencies from `requirements-dev.lock`. Only `worker` adds the CPU embedding runtime
from `requirements-worker.lock`. Its dependency layer is built before source is copied,
so ordinary source changes reuse the installed runtime. BuildKit also caches downloaded
worker packages for rebuilds. The three Python namespaces
are installed editable in both images. LLM/VLM weights and servers stay external.

The supplemental worker lock resolves [`requirements-worker.in`](../requirements-worker.in)
against the existing app lock and [`embedding-runtime.constraints`](../configs/embedding-runtime.constraints).
It pins the P10-tested Transformers/protobuf versions and the CPU PyTorch build.
PyTorch comes from its [official CPU wheel index](https://download.pytorch.org/whl/cpu),
using the installation approach described by [PyTorch](https://pytorch.org/get-started/locally/).
There are no CUDA runtime packages in this default image. Regeneration commands are
in [Development](Development.md#dependency-maintenance).

To rebuild the existing services after this packaging change:

```sh
docker compose build backend worker
docker compose up -d backend worker
docker compose exec worker python -m recallcam_worker.runtime_check
```

This introduces no migration and preserves existing volumes and uploaded media. Direct
Docker builds should select `--target app` or `--target worker` explicitly. The worker
still starts in media mode and reports missing indexing stages honestly.

Frontend dependencies are installed as Linux-compatible packages in its image. Source/public and selected config files are mounted; host `node_modules`, `.next` and `.env.local` are excluded. Next.js writes cache in the container filesystem, avoiding host/container native-binary mixing. After a dependency/lockfile or Dockerfile change, rebuild with `docker compose up --build -d`.

Frontend/backend source reloads automatically. Restart worker after its code changes. Recreate services after environment changes; restarting alone retains the previous container environment. Next.js server config changes require restart/recreation when necessary.

`app_data` shares scratch files at `/app/data` between backend/worker. The persistent
`model_cache` remains mounted at `/home/app/.cache`, with `HF_HOME` set to its
`huggingface` directory. The non-root worker can write it. Future model loading can
reuse downloaded embedding weights across container recreation; builds and startup
do not download pretrained weights. LLM/VLM service weights stay outside this cache.
Original/derived media still uses S3; scratch storage is not durable evidence storage.
Infrastructure volumes retain database, queue, vector index and object storage.
`docker compose down -v` deletes named volumes and their contents.

## Device and deployment scope

This is a development stack with reload and bind mounts, not an immutable production deployment. Base images select supported ARM64/AMD64 architecture without forcing emulation on Apple Silicon.

Linux containers on macOS do not expose Apple's MPS accelerator. Local CV/embedding configuration must suit the container (CPU/automatic fallback until another supported runtime is configured). Native Qwen/LLM serving can retain host acceleration. Linux/NVIDIA deployments need deliberate GPU/runtime configuration before selecting CUDA; an environment string alone does not expose the GPU.

The default worker is CPU-only on Linux ARM64/AMD64. `EMBEDDING_DEVICE=auto` resolves
to CPU; explicit `cpu` works, while explicit `cuda` or `mps` fails rather than silently
falling back. The P10 adapter's generic device support is unchanged. A GPU deployment
needs a separately validated image/lock and Compose GPU configuration. The backend's
future R03 text-query encoder also needs its own explicit runtime decision before live
retrieval; this change does not install embeddings into the backend.

## Verification status

At the user's request, no Docker build, Compose launch/config validation, HTTP requests, automated tests, typechecks or browser checks were run for this change. Health checks execute when the user starts the stack; they are not a claim of verified deployment. The earlier native database migration does not validate these images or network paths.

## Recording uploads and service presence

The Python image already installs FFmpeg/FFprobe. New locked boto3/Redis dependencies require a rebuild. [Recording library](Recording_Library.md) describes migration 0002, limits, browser-facing `S3_PUBLIC_ENDPOINT_URL`, temporary private playback and standby heartbeat status. Set the public storage URL to the browser-reachable host/port, retaining the internal Docker endpoint for SDK transfers. `BACKEND_PROXY_TIMEOUT_SECONDS` controls the upload rewrite timeout, and `UPLOAD_MAX_BYTES` is passed to the front container to set Next's rewrite body limit (`proxyClientMaxBodySize`). No model pipeline is started. For this slice no images or migration were executed by the agent; only migration failure logs were read and the identified source error corrected.

The later media worker adds RQ and migration 0003. [Playback preparation](Playback_Preparation.md) lists the rebuild/migrate/recreate commands and `PLAYBACK_CONVERSION_*` settings, now passed through Compose. It runs CPU FFmpeg in the worker, using shared scratch storage and private S3 artifacts. This change was not built, started, migrated or tested by the agent. Existing Python images must be rebuilt before the source imports RQ.

## Repeatable deployment verification

See [P04 CI and deployment checks](CI_and_Deployment.md) for the explicit service check command and disposable CI stack. Historical results above apply to their recorded revisions.

## Worker runtime verification

The P04 worker embedding packaging update adds `WORKER_IMAGE`, the separate targets,
the locked CPU runtime and an offline [runtime check](../worker/src/recallcam_worker/runtime_check.py).

18 December 2026, `feat/p04-worker-embedding-runtime`, based on main `c72de28`:

- `python3 scripts/check.py` passed on macOS ARM64 after the final cache-permission
  fix: 703 tests passed, one pretrained-model opt-in test skipped, all 37 frozen
  contracts matched, migrations through 0008 had no schema drift, Ruff/Black and
  the frontend typecheck/production build passed. Service checks and disposable
  stack/image cleanup passed.
- The worker ran a tiny random SigLIP image/text model offline on CPU with
  torch 2.16.0+cpu, Transformers 4.57.6, Pillow 12.3.0, SentencePiece 0.2.3 and
  protobuf 7.37.0. `pip check` and declared-extra checks passed.
- Both the standalone image without volumes and the Compose-mounted cache were
  writable by the non-root worker. Backend/migration targets had no torch or
  Transformers installation. Dependency layers were reused on the final rebuild.
- All 27 PyPI pins have compatible Python 3.12 Linux AMD64 wheels. The official
  AMD64 CPU torch wheel exists and declares the same dependencies as ARM64.
  This is metadata verification; Windows/AMD64 execution and GPU deployment remain
  unverified.

Slow package downloads required checksum-verified local wheel caching for the lock
and initial build. The committed lock contains portable version pins, with no local
wheel paths. Regeneration uses the documented pip-tools command.

These checks did not activate P10, download pretrained weights, measure model
quality or change the existing camera/recording database. Live stage registration
remains pending the real pipeline handoffs.

## CV runtime verification

P04 extension, owner Mohamed Elgheith, based on main `1429d44` (P08/P09 handoff).
Implemented on `feat/p04-worker-cv-runtime`; the full local gate passed on
19 December 2026 on macOS ARM64 with Python 3.12.14 and Linux CPU containers.

The official [Ultralytics headless distribution](https://docs.ultralytics.com/quickstart)
provides the same import/API without GUI OpenCV. The worker's supplemental lock selects
`ultralytics-opencv-headless==8.4.248` and `torchvision==0.29.2+cpu`, constrained alongside
`torch==2.16.0+cpu` and the existing embedding pins. Neither the regular Ultralytics
wheel nor GUI OpenCV is installed, avoiding overlapping module providers or a broken
`pip check`. Backend/migration targets remain lightweight. Locks target Python 3.12
Linux; the default remains CPU-only, without exposing Mac MPS or a Windows host GPU.

The worker image defaults `YOLO_CONFIG_DIR=/home/app/.cache/ultralytics`,
`YOLO_AUTOINSTALL=false` and `YOLO_OFFLINE=true`. The persistent `model_cache` volume
covers both HF and Ultralytics directories. The non-root worker creates its CV settings
when first needed; the detector enforces `sync=false` before construction/prediction,
also when old settings exist. Auto-install is disabled and offline mode suppresses
upstream connectivity probes. Model weights must be supplied as a local file to the
existing `YoloDetector(weights=...)` port; packaging adds no new stage wiring or
effective job-setting capture.

`python -m recallcam_worker.runtime_check` checks both extras, both writable caches,
CPU torchvision native NMS, OpenCV PNG round trip and P08 inference over synthetic
pixels with temporary random YOLO11n weights. It also runs the existing tiny random
SigLIP check. The local runner executes it with `--network none`, so no pretrained
weights, remote assets or native VLM/LLM requests are required. The adapter copies
immutable frame bytes into writable NumPy arrays before Torch conversion. Random-model
results verify runtime compatibility, not detection quality or speed. Cache permission
checks run both in a fresh standalone image and with Compose volumes.

Rebuild after dependency changes with `docker compose build backend worker`, then
follow migration/startup instructions for the current main. This packaging itself adds
no migration; P09's upstream migration 0009 is still required for tracks/events. Keep
P09 selection/final chunks (Ali/Gheith Mahmoud), remaining stages and P15 publication
pending. Media/retention operation and explicit Process behavior remain the same.

Verification: `python scripts/check.py` completed with **889 passed, one opt-in skip**.
The app image stayed lightweight, worker extras passed dependency checks, and both
caches passed standalone/shared-volume permission checks. Offline P08/embedding checks
passed without the read-only NumPy warning. Ruff, Black, all 37 contracts, deployment/storage/FFmpeg
checks, migrations through 0009 without drift, frontend typecheck/production build
and disposable cleanup passed. The initial registry-stalled run was restarted;
these results are from the complete rerun after the buffer correction.

The lock was resolved with pip-tools 7.5.3 using checksum-verified cached wheels to
avoid slow repeated downloads; temporary local URLs were normalized to version pins.
It contains no host paths. Windows/AMD64 execution, pretrained footage accuracy,
GPU operation and live stage integration remain unverified/pending.


## Native model startup checks

Compose enables worker-owned LM Studio VLM discovery and synthetic JIT warm-up, with
LLM discovery remaining GET-only. See [System Health](System_Health.md#lm-studio-reachability-and-residency)
for states, idle admission locking, deadlines and privacy. The backend serves saved
status; it starts no background model work. Native/external serving remains outside
Docker. Recreate backend and worker after changing these environment settings.
The isolated validation runner overrides the two model flags to false.

## Processing profile

Compose defaults `PROCESSING_CONFIG_PATH` to `/app/configs/processing.baseline.json`. This shared secret-free profile is tracked and included in image contexts, and is read by the backend when registering or explicitly resolving an unstarted job. Private `.env` keeps URLs, credentials, devices and local paths. An explicitly blank profile path still leaves jobs configuration-pending. Configuration never bypasses stage/publication admission. The production stage registry is now connected; supplying a complete profile can make explicitly queued jobs runnable; see [manual acceptance](Full_Processing_Pipeline.md). See the [profile guide](Processing_Configuration.md) for exact model pins, downloads and immutable retries. No model weights are bundled or downloaded by this configuration.

## Index cleanup maintenance

Migration 0014 adds [P15 index destination/cleanup records](Index_Cleanup.md). The media worker scans eligible work at `INDEX_CLEANUP_INTERVAL_SECONDS=10`, independently of opt-in recording expiry. This enables no AI indexing. Indexed manual deletion can return 202 while the worker finishes physical cleanup. Recreate backend/worker after environment changes.


## Connected processing runtime

The [full runtime](Full_Processing_Pipeline.md) uses the existing worker image's
CV/embedding packages, stage factories and HTTP VLM/LLM adapters. No new service,
image dependency, environment key or migration is introduced. The worker and backend
were rebuilt and recreated through Compose on 21 December 2026 from
`feat/p03-full-processing-pipeline` with the shared baseline profile. Full live
recording acceptance remains for the user's testing.

## Temporal grounding container

[query-grounding](Temporal_Grounding_Service.md) reuses the locked CPU worker image
for request-time inference. It has no queue consumer or DB/storage credentials and
no host port. The application backend supplies authorized bounded PNG samples and
calls HTTP; only the separate inference process loads encoder weights.

## Query encoder containers

`query-text-embeddings` and `query-visual-embeddings` reuse `WORKER_IMAGE` and the
shared model cache, but run only HTTP query encoding. They publish no host ports
and receive no database/storage credentials. Startup/liveness loads no weights;
inference is lazy and cache-only by default. The first real dense retrieval waits
boundedly for a cold model load (`QUERY_ENCODER_WARMUP_TIMEOUT_SECONDS`, default 120 s).
See [configuration and startup](Query_Embedding_Services.md).

## Standing queries and SMTP

[R14](Standing_Queries.md) adds migration 0015, worker maintenance and SMTP configuration.
Both opt-in flags default off. The existing worker image includes the request/index
adapters; no additional inference model, service or dependency is introduced. Recreate
backend and worker after changing environment; SMTP secrets never enter the frontend.
