# Temporal grounding service (R06 hosting / R18 integration)

Mohamed Elgheith owns this serving integration, using Gheith Mahmoud's existing R06
baseline. It does not replace Boutheina's R07 trained grounder or claim its evaluation
results. The frozen R01 candidate/moment and P01 timeline contracts are unchanged.

## Request path

1. The answering agent calls `ground_moment` for a candidate already returned by search
   or event retrieval. Summaries must first be resolved to searchable candidates.
2. The backend's caller/plan-bound adapter rechecks the account, authorized camera,
   published revision and original-recording metadata. It clamps the padded window to
   the recording and the planned period, capped at 150 seconds.
3. The existing private frame loader downloads and verifies the original's size and
   SHA-256 in temporary scratch storage. It samples the window at 1 FPS by default,
   retaining actual decoded timestamps, bounded PNG dimensions and original offsets.
4. It sends those PNG samples, query, candidate and window to the internal HTTP service.
   No model-supplied path, storage key or URL is accepted by the service.
5. `query-grounding` uses the processing profile's pinned visual encoder for both text
   and frames. The unchanged R06 similarity/smoothing/relative-threshold algorithm
   returns `GroundedMoment` records, or an empty list for an indistinguishable curve.
6. The HTTP client validates identities, chunks, time bounds and absolute/relative
   agreement. The private adapter rechecks account/publication/original metadata after
   inference, and R09 rechecks visibility before exposing evidence.

The request shares the remaining agent tool budget with decoding and HTTP. Frame
extraction kills/reaps FFmpeg on timeout. An already running inference can finish
inside its service after a caller disconnects; it creates no durable background job.
Existing in-memory grounder ports remain compatible; this HTTP adapter supports the
cooperative `ground_with_timeout` extension.

## Service and configuration

Compose's `query-grounding` reuses the locked CPU worker image but runs only the
HTTP inference process. It has no database, Redis or object-storage credentials and
publishes no host port. It shares only source/config mounts and the existing model
cache. It loads weights lazily, reuses them and handles one inference at a time.
This separate process adds model RAM even if another query service uses the same
encoder; model files are shared through the cache.

| Variable | Default / meaning |
| --- | --- |
| `QUERY_GROUNDING_BASE_URL` | `http://query-grounding:8000` for the application caller |
| `QUERY_GROUNDING_API_KEY` | Optional internal bearer credential, shared by caller/service |
| `QUERY_GROUNDING_PROFILE_PATH` | `/app/configs/processing.baseline.json` in Compose |
| `QUERY_GROUNDING_DEVICE` / `THREADS` | `cpu` / `2` |
| `QUERY_GROUNDING_OFFLINE` | `true`: cached weights only, no implicit downloads |
| `QUERY_GROUNDING_FPS` | `1`, bounded to 0.2–2; frame cap still applies |
| `QUERY_GROUNDING_MAX_FRAMES` | `150` |
| `QUERY_GROUNDING_MAX_WINDOW_SECONDS` | `150` |
| `QUERY_GROUNDING_MAX_EDGE` | `256` pixels |
| `QUERY_GROUNDING_TIMEOUT_SECONDS` | `45`, also bounded by remaining agent time |
| `QUERY_GROUNDING_EXTERNAL_PROVIDER_APPROVED` | `false`: do not send footage to an external grounding endpoint without explicit approval |

Both `.env.example` and the developer's private `.env` get these keys. Existing
nonempty private endpoints/credentials are preserved. Changing environment requires
container recreation, not just restarting a process. Linux containers use the CPU
runtime; MPS is unavailable inside Docker on macOS.

```sh
docker compose up -d --build query-grounding
# Apply changed caller settings when ready to test the application:
docker compose up -d --force-recreate backend
```

Startup/liveness does not load a model. Missing cached weights produce a truthful 503
on inference. An explicit cache-population operation can opt in to downloads:

```sh
docker compose run --rm --no-deps -e QUERY_GROUNDING_OFFLINE=false query-grounding python -c 'from recallcam_backend.query.grounding.service import GroundingService,load_encoder; from recallcam_shared.settings import Settings; s=Settings(_env_file=None); g=GroundingService(s,load_encoder); load_encoder(g.model,s)'
```

## Private HTTP envelope

`POST /ground` accepts `{query, candidate, window, frames}`. The existing candidate
and window objects are unchanged. Each frame is `{reference: FrameReference, png:
base64_string}`. References must match the candidate video/camera/revision and timeline,
be strictly ordered, and cover the configured sampling grid within decoder tolerance.
The body is capped at 64 MiB, each decoded PNG at 256 KiB and the frame list at 150.
The response remains `{"moments": [GroundedMoment, ...]}`.

`GET /health/live` reports only process liveness and is the Compose probe.
`GET /health/ready` returns 503 until a successful request; it is not a quality check.
All endpoints except liveness require the configured bearer key when nonempty. Busy
requests return 429, malformed/oversized scopes and frames return 422/413, and
model/cache failures return 503. Neither query/image bodies nor credentials are logged.

The R06 baseline does not guarantee a semantically correct moment merely because it
returns one. Threshold calibration and quality evaluation stay with the algorithm
owners. This service does not fix caption omissions, summary timing, tool-choice policy
or person counts. Clickable answer timestamps remain a separate navigation feature.

## Verification and merge status

Implemented on `feat/r06-temporal-grounding-service`, integrating main `fb5d468`
after the query-embedding feature was validated and merged. The earlier Docker
availability blocker is resolved. Main's query encoder services and P06 FFmpeg
batch-bound fix are preserved.

Focused grounding, baseline and private-frame checks passed: **46 passed, 5 skipped**.
These exercise synthetic HTTP vectors, R01 output compatibility, frame timing,
authorization/revocation, limits, failure responses and scratch cleanup. Skips cover
unconfigured database tests and opt-in real-model checks in that focused run. After integrating main, the full local gate passed: **1,344 Python tests passed,
3 skipped**, plus **10 frontend timestamp tests**, lint/format, all contracts,
migrations/schema drift, container integration, frontend production build and
disposable-stack cleanup. The first run caught a merge-introduced formatting issue;
it was fixed before this passing repeat. No application volumes were reset.

The new service was started separately. A live recording smoke check did not execute
because the developer application's backend was stopped. No backend/worker restart,
LLM/VLM request, model download or original/index mutation was performed. Real cached
model/recording and chat acceptance remain pending; passing fixture tests do not
establish temporal localization quality.

Mohamed Elgheith authorized merging the serving integration after its passing local
gate. R06 algorithm accuracy/calibration and benchmark evaluation remain Gheith
Mahmoud’s responsibility; real-model integration acceptance is still unverified.
