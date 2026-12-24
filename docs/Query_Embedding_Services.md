# Query embedding services (P04 / R18)

The online query workflow now has two internal CPU inference services. They reuse
Gheith Mahmoud's existing P10/P13 encoders and the tracked processing profile, so
queries and indexed footage occupy the same embedding spaces. This implements the
serving handoff for R03; it does not implement temporal grounding, change the
processing pipeline, or prove retrieval accuracy.

| Compose service | Existing encoder | Searches |
| --- | --- | --- |
| `query-text-embeddings` | `E5Encoder.encode` | Caption and summary vectors |
| `query-visual-embeddings` | `SigLIPEncoder.encode` (text tower) | Visual chunk vectors produced by the same model's image tower |

Both reuse the locked CPU worker image. Their command starts only the embedding
HTTP application, not an RQ consumer, scheduler or indexing job. They have no database,
Redis or object-store credentials and publish no host ports. The application API
continues to call HTTP and has no torch/transformers dependency. VLM/LLM hosting is
unchanged. The new processes can coexist with indexing; their memory is additional
to the worker and any native models.

## Configuration and identity

`.env.example` supplies internal URLs, pinned query model IDs/versions, spaces,
dimensions and P13 collection names for `configs/processing.baseline.json`.
Personal `.env` remains ignored. Service URLs, optional bearer keys, CPU/device
selection and thread count are deployment configuration; shared model pins stay in
the processing profile.

- `QUERY_TEXT_EMBEDDING_*`, `QUERY_CAPTION_COLLECTION`, `QUERY_SUMMARY_COLLECTION`:
  the text query deployment and indexed destinations.
- `QUERY_VISUAL_EMBEDDING_*`, `QUERY_VISUAL_COLLECTION`: the visual query deployment.
- `QUERY_EMBEDDING_PROFILE_PATH`: service-side shared profile, default
  `/app/configs/processing.baseline.json` in Compose. This is separate from the
  backend's optional processing admission path.
- `QUERY_EMBEDDING_DEVICE=cpu`, `QUERY_EMBEDDING_THREADS=2`: portable defaults.
  CUDA/MPS need a suitable deployment; Linux containers on macOS cannot use MPS.
- `QUERY_EMBEDDING_OFFLINE=true`: use only already cached weights. No implicit
  model download is allowed in this default configuration.
- `QUERY_EMBEDDING_ROLE`: selected as `text` or `visual` by each Compose service.

Services reject deployment identities that disagree with the selected profile.
Each result includes model ID, exact model revision, embedding space and dimension.
When `QUERY_*_EMBEDDING_MODEL_VERSION` is set, the backend requires this fingerprint
to match before using vectors. The existing R03 reader also checks the collection's
embedding space. External services remain configurable; either provide the same
metadata or leave the optional version check blank and verify compatibility separately.
Never substitute an unrelated encoder or clear checks just to get results.

Indexing prefixes E5 documents with `passage: `; query encoding must use `query: `.
The service calls the same `E5Encoder.encode` as other queries, removing at most one
incoming `query: ` prefix first. The existing HTTP client's default prefix therefore
is not applied twice. Visual queries do not get an E5 prefix.

## Startup and caches

From the repository root:

```sh
docker compose up -d --build query-text-embeddings query-visual-embeddings
# Recreate the backend to apply changed root .env values; restart alone is insufficient.
docker compose up -d --force-recreate backend
```

Services reuse `model_cache`, the same Hugging Face cache as the worker. They load
lazily on the first embedding request, then reuse the loaded encoder. Each service
allows one load/inference at a time; a concurrent request gets HTTP 429 with
`Retry-After: 1`. There is no periodic warm-up, startup probe or page-load model request.
Model-load failure returns 503, not fabricated or empty vectors. A new checkout without
cached weights needs an explicit download; don't wait for one silently during development.

The first real dense retrieval waits for a cold service instead of silently skipping its
retrievers. `HttpQueryEncoder` (`backend/src/recallcam_backend/query/http_adapters.py`)
retries HTTP 429 and client read timeouts within
`QUERY_ENCODER_WARMUP_TIMEOUT_SECONDS` (default 120 s; 0 disables the wait and restores
immediate failure). Connection errors, HTTP 503 and rejected or incompatible responses
still fail immediately. Caption and summary share one text encoder in a search, and an
exhausted wait leaves that encoder unavailable for the rest of the same search, so the
other retrievers and query rewrites do not repeat it; each new question creates a new
encoder. This applies to normal questions, standing-query evaluation in the worker and
`configured_search` evaluation tools, without loading weights in FastAPI or sending a
model request on a timer, startup probe or page load. `collect --warm-up` disables this
wait and keeps its own retry loop for up to 300 s.

To explicitly populate a missing cache, run the following for the text service and
then repeat with `query-visual-embeddings`. This can download large model files:

```sh
docker compose run --rm --no-deps -e QUERY_EMBEDDING_OFFLINE=false query-text-embeddings python -c 'from recallcam_shared.embeddings.service import load_encoder, model_settings; from recallcam_shared.settings import Settings; s=Settings(_env_file=None); load_encoder(s, model_settings(s))'
```

The cache survives container recreation. No footage or query embedding is saved by
the service. Cached weights and loaded model RAM are separate from persisted index
storage. Models remain loaded until service restart; there is no automatic unloading.

## HTTP contract and acceptance

- `GET /health/live`: process liveness only; never loads weights. Compose checks this.
- `GET /health/ready`: 503 before a successful embedding, 200 afterwards; no inference.
- `GET /v1/models`: configured identity, not proof that weights are loaded.
- `POST /v1/embeddings`: `{model, input: string | string[], encoding_format?: "float",
  dimensions?: integer}`. Returns ordered `{object: "list", model, model_version,
  embedding_space, dimensions, data: [{object: "embedding", index, embedding}]}`.

All endpoints except liveness require the corresponding service bearer key when
configured. Requests are capped at 128 KiB, 16 texts, and 4096 characters per text.
The existing encoders additionally apply their trained token limits. Wrong model,
dimensions or invalid input fails before loading weights. Queries and credentials
are not included in diagnostic messages.

A cold first dense retrieval now waits boundedly for each service. An explicit direct
embedding request is still useful before a demonstration or a timed evaluation so model
loading happens before the first question; model loading can exceed the normal
query-service timeout, so use a timeout at least as large as
`QUERY_ENCODER_WARMUP_TIMEOUT_SECONDS`. This also distinguishes process liveness from
inference readiness. The following uses existing private settings without printing keys
or vectors:

```sh
docker compose exec -T backend python - <<'PY'
import httpx
from recallcam_shared.settings import Settings
s = Settings()
for role in ('text', 'visual'):
    prefix = 'query_' + role + '_embedding_'
    key = getattr(s, prefix + 'api_key').get_secret_value()
    headers = {'Authorization': 'Bearer ' + key} if key else {}
    with httpx.Client(timeout=120) as c:
        r = c.post(str(getattr(s, prefix + 'base_url')).rstrip('/') + '/embeddings',
                   headers=headers,
                   json={'model': getattr(s, prefix + 'model_id'), 'input': ['a person carrying a backpack']})
        r.raise_for_status()
        result = r.json()
        print(role, 'OK', result['model_version'], len(result['data'][0]['embedding']))
PY
```

Then ask a descriptive question in Investigate and inspect `search_chunks` activity.
Existing authorization, publication, citation and deletion checks remain in R03/R09.
This feature does not force the LLM to choose a tool or fix planner/counting/caption
quality. `ground_moment` uses a separate [grounding deployment](Temporal_Grounding_Service.md),
whose implementation and acceptance status are tracked independently.

## Verification

The full local gate runs with disposable volumes and no pretrained model downloads.
Both service processes start and pass liveness without loading models. Tests exercise
the service-to-backend HTTP contract with synthetic vectors, single-prefix handling,
model reuse, bearer access, bounded inputs, busy/failure responses and identity rejection.
On 21 December 2026 the complete local gate passed: **1,312 tests passed, 3 skipped**,
with lint/format, all 37 contracts, migrations/schema drift, container checks, frontend
typechecking/production build and disposable cleanup successful. The gate was repeated
after the final service authorization cleanup.

Real cached-model checks on this machine also passed for both pinned encoders: each
returned a 768-dimensional vector with unit norm, and the caption, summary and visual
collection spaces matched the deployed profile. Existing R03 `DenseRetriever` calls
through these HTTP services returned three published results for each of the caption,
summary and visual collections. This verifies serving/search integration on existing
HallWide data, not retrieval quality or an LLM tool-choice policy. No pretrained weights
were downloaded, no LLM/VLM requests were sent and no recording/index data was changed.

The two new services were started in the developer stack. The application backend was
not recreated during this change, so its old environment still needs the startup step
above before a chat uses the new URLs. Full UI/LLM acceptance remains with the user.
Temporal grounding is implemented separately in [the grounding service](Temporal_Grounding_Service.md);
its live model/recording acceptance remains separate from these encoder checks.

## Latest-main integration verified

Integrated main through `78e55e5` without conflicts, including the P06 FFmpeg batch-bound fix. The first repeat gates could not complete because OrbStack stopped during startup.
After the user restored Docker, both failed disposable projects were cleaned up and
the required repeat gate passed: 1,330 Python tests passed, 3 skipped, 10 frontend
timestamp tests passed, and lint/format, contracts, migrations, builds and cleanup
succeeded. Application volumes were not deleted or reset. Merge is authorized.
