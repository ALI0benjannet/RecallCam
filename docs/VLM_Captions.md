# P11 VLM captions

## Current handoff

The [HTTP client](../shared/src/recallcam_shared/inference/vlm.py) and [captioning logic](../worker/src/recallcam_worker/captioning.py) can be used independently with supplied inputs. They use the unchanged P01 `CaptionRequest`, `Caption`, final `Chunk`, `FrameReference`, `FrameSelection`, `Track` and `Event` records. The [versioned prompt](../configs/prompts/caption.v2.md) is `caption.v2`; `caption.v1` is retained for comparison and for retrying jobs that captured it.

The [caption stage](../worker/src/recallcam_worker/stages/captions.py) now consumes
committed P06 preparation and P09 perception manifests through
[`ManifestCaptionSource`](../worker/src/recallcam_worker/caption_sources.py). P09's final
chunks and selections are available. Stage outputs include generated captions and
explicit static skips. The [production runtime](Full_Processing_Pipeline.md) now registers this factory with
the remaining real stages and claim-bound P15 publication. Full-flow acceptance is
pending; no real recording was indexed for this integration.

## VLM service configuration

The current shared processing baseline (`recallcam-baseline/2`) uses
`gemini-3.5-flash-lite` through Gemini's OpenAI-compatible endpoint, with the
provider-managed version and `caption.v2`. The free tier is used for this
experiment; current free-project observations report 15 RPM and roughly 500
requests per day for this model, with limits applied per project and changeable
in AI Studio. Free-tier content is used to improve Google's products, so this
deployment sends selected surveillance frames and CV context to Google. The team
recorded approval for this experiment by enabling `LLM_EXTERNAL_PROVIDER_APPROVED`;
that existing flag is enforced by the LLM router, not by `HttpVLMClient`.

```dotenv
VLM_API_STYLE=openai-compatible
VLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai
VLM_MODEL_ID=gemini-3.5-flash-lite
VLM_API_KEY=
VLM_TIMEOUT_SECONDS=180
VLM_MAX_RETRIES=2
VLM_MAX_OUTPUT_TOKENS=2048
VLM_MAX_FRAMES=8
VLM_MAX_IMAGE_BYTES=2097152
```

`VLM_MAX_OUTPUT_TOKENS` is higher than the old Qwen value because Gemini thinking
tokens count toward the output budget. The local LM Studio alternative remains
supported: use the exact served identifier (previously `qwen/qwen3-vl-4b`), set
`VLM_API_STYLE=lmstudio-native`, and point `VLM_BASE_URL` at the server root such
as `http://host.docker.internal:1234` (or `http://127.0.0.1:1234` outside Docker).
The native client posts to `/api/v1/chat` with base64 JPEG/PNG image inputs,
`store=false`, an empty integrations list and no previous response ID. It creates a
fresh request for each chunk. The alternative client uses OpenAI-compatible image
messages at `/chat/completions`. These formats follow
[LM Studio native chat](https://lmstudio.ai/docs/developer/rest/chat),
[Chat Completions](https://lmstudio.ai/docs/developer/openai-compat/chat-completions)
and [Gemini OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai).

Compose passes these settings to the Python services. For an OpenAI-compatible
deployment, set a base ending in `/v1` or Gemini's `/v1beta/openai`; the client
appends `/chat/completions`. No URL is hardcoded in the application. Changing the
endpoint does not authorize sending restricted footage to another provider. Jobs
capture their model ID in the immutable processing snapshot, so changing
`VLM_MODEL_ID` requires a new Process job rather than Retry of an old job.

Limits are deployment defaults, separate from Ali's selection policy. Oversized images or selections fail explicitly. The adapter does not silently resize, sample or remove selected frames. The timeout budget spans retries and backoff, and each HTTP operation receives the remaining timeout. As with synchronous HTTP clients, socket timeouts do not provide hard process cancellation. Successful replies arriving after the deadline are rejected.

Authentication errors and rejected requests are not retried. Transient connection/timeouts and HTTP 408, 429, 500, 502, 503 and 504 have bounded retries. Redirects are rejected. Errors exclude response bodies, prompts, images and credentials. LM Studio reasoning output is ignored, tool output is rejected and incomplete or empty content fails. The reply exposes elapsed request time and native token/first-token metrics when present. Cache hits are not inference measurements.

## Captioning interface

Construct a `Captioner` with a `HttpVLMClient` and effective P01 `ModelSettings`. Capture the exact served model ID, actual artifact/version and `prompt_version="caption.v2"`. Captured `caption.v1` jobs remain retryable with their original prompt version plus the bounded correction retry. An artifact version must come from deployment configuration. The server's model instance identifier is not an artifact version. The stage requires these settings from the immutable P03 job snapshot. Capturing complete effective settings in ordinary Process requests remains a separate integration step.

Supply `CaptionInputs` with the final chunk, P09 selection, `CaptionFrame` items pairing frame references with image bytes, and matching typed event/track context. The caller resolves private storage references. This component does not download images from arbitrary URLs or accept model-generated storage locations.

The captioner checks camera, video and revision identity, frame coverage, chronology and original relative/absolute timestamps. Selected frames are sent in chronological order. Events must belong to the chunk and share its timeline, and supplied event IDs must match the selection. The application attaches timestamps and provenance to the returned `Caption`.

`caption_many` runs requests sequentially, one chunk per request. A request may contain several selected frames. This layer accepts P09's selection and does not implement activity detection, deduplication, static fallback intervals or CV itself.

The prompt requests short, factual English descriptions of observable clothing, carried objects and actions, mentioning fixed surroundings when useful. It forbids identity, protected attributes, intent, criminality, sound and invented timestamps. Text visible inside images is scene data. For this first implementation, entry and exit claims require a cited matching CV event. A still alone cannot establish those transitions.

The model returns JSON containing `text` and `supporting_event_ids`. The `caption.v2` prompt explicitly restricts `supporting_event_ids` to supplied `event_id` strings, forbids track IDs/numbers and requires an empty array when the supplied events list is empty. The captioner validates its shape and rejects unknown event references, authored clock/date strings and a conservative set of prohibited personal attributes or unsupported entry/exit terms. If a caption uses entry or exit wording and cites an event from the same track but omits the single supplied matching event, the captioner attaches that supplied event ID before validation. After a rejected reply it makes one bounded correction request with the validation reason and entry/exit remedy appended to the prompt; a second rejected reply fails the stage. These checks supplement the prompt. They are not a complete semantic or multilingual safety classifier and do not prove caption accuracy. Model-quality evaluation remains required.

A validated static selection with no VLM inputs returns `None`, leaving the explicit P09 skip reason as coverage evidence. It does not generate a claim that nothing happened. Cross-chunk reuse is rejected until its upstream handoff is implemented and validated.

## Cache and persistence boundary

An optional caller-owned mapping caches successful captions for the same chunk inputs. The key includes camera/video/index/chunk identity, original times, frame references and byte hashes, media types, selection, typed context, model/version and prompt content. Cached results are copied before returning. Different chunks or changed evidence produce separate keys. Failures are never cached.

Caption IDs are deterministic for the same effective inputs. The standalone mapping
remains optional; the stage adds durable exact-input caching in private object storage.
Cross-chunk similarity reuse is still rejected.

## Stored-manifest stage

`configured_caption_stage(factory, storage, settings)` constructs one HTTP client per
video, reuses it sequentially and closes it on every exit. It is now bound to P03 by the production registry; isolated runner defaults remain inert.

The factory uses `writer.execution_settings(settings)` to combine the job's
[captured model and HTTP limits](Processing_Configuration.md) with current
deployment endpoint/credentials. A later environment change cannot silently alter
the attempted job's VLM model ID, frame limits or timeout/retry/output policy.

- Upstream stages must be `succeeded` with matching job/revision/config checkpoints.
  Only the committed batch range is read, using canonical stage keys, without scanning
  unfinished objects. Missing/conflicting chunks, selections, scopes and frames fail.
- P09 boundaries must match the current P06 baseline. Selected frames must be P06
  candidates. Only the selected private `frames/{frame_id}.jpg` objects are loaded,
  within the revision/bucket and configured image/count limits. Static chunks cause
  no image download and no HTTP request.
- One chunk is one checkpoint batch. `processed/total` count covered chunks, including
  explicit skips, so an all-static video can complete this stage without inference.
- An internal `p11-output/1` envelope contains the unchanged P01 Chunk, FrameSelection,
  optional Caption, effective model settings, job/config identity and input/plan hashes.
  It is not a modification of the frozen 37-record processing schema.
- Exact successful results are written under `captions/cache/{input_hash}.json` before
  checkpointing. The hash includes original image bytes, typed evidence, model/version
  and prompt. A crash after HTTP but before checkpoint can reuse this validated result.
  Authentication/storage errors are not cache misses. Invalid responses are not cached.
- Checkpoint manifests are content-addressed under `captions/batches/`; a late attempt
  cannot replace the object a committed checkpoint references. P03's fenced
  `persist(session)` callback writes `caption_outputs` in the checkpoint transaction.
  Conflicting database replays are rejected. A retry verifies the saved prefix and
  latest manifest against the same source/config/prompt plan before proceeding.
- Committed frame assets remain immutable within their revision. Resume checks source
  metadata and committed outputs; it does not re-download images for committed chunks.
  Pre-checkpoint cache reuse hashes the actual downloaded images.

Migration `0012_caption_outputs` adds one row per revision/chunk, including static
coverage. `load_captions(session, revision)` supplies P12/P13 with generated P01 captions;
`load_caption_outputs` also supplies final chunks and static selections for summary
coverage and index validation. Ons and Gheith Mahmoud own connecting those consumers.
No API or Redis image/caption payload is added.

All artifacts remain under `videos/{video_id}/indexes/{revision}/captions/`. Existing
manual/retention prefix deletion removes them, and the video FK cascades PostgreSQL
rows. Cleanup of artifacts written late by expired workers and broader reprocessing
coordination remain P15 admission prerequisites; this stage alone does not enable live
execution or publication.

## Verification

The [18 December real local Qwen check](Live_VLM_Verification.md) exercised this
captioner through the backend container and native LM Studio HTTP service. All three
supplied caption cases were accepted: 35.04 s HTTP with the model initially unloaded,
3.25 s for a warm distinct single frame and 4.88 s for four frames of another view.
These are limited smoke observations with manually selected inputs, not an independent
benchmark or live P06/P09 integration. The guide records R10 quality/filter findings.

[HTTP tests](../tests/test_vlm_client.py) use `httpx.MockTransport`; [caption tests](../tests/test_captioning.py) use synthetic P01 records and image bytes. They check provider payloads, retries, deadlines, static skips, context isolation, original timestamps, event citations, cache keys and the absence of live stage registration. They perform no real inference or quality benchmarking.

Run `python scripts/check.py` for the required isolated local pipeline. Results and remaining handoffs are recorded in [Feature status](Feature_Status.md). A successful mocked test does not establish LM Studio availability, caption accuracy or performance on real footage.

On 17 December 2026, 43 focused tests and the full `python scripts/check.py` pipeline passed on macOS ARM64, with 559 tests in total. Ruff, Black, all 37 frozen contracts, migrations through 0007, schema drift, frontend production compilation, service checks and disposable cleanup passed. No live LM Studio request or real-footage quality/performance test was run. Windows serving and native inference availability remain unverified. The ignored local `.env` was updated to the selected model ID and missing VLM limit settings without committing credentials.


20 December 2026, `feat/p11-caption-stage`: stored-manifest, HTTP, PostgreSQL,
recovery, static-coverage, deletion and real FFmpeg P06/P09 handoff checks added.
The full local gate passed on macOS ARM64/Linux containers: **1,046 passed, one
opt-in skip**, all 37 frozen contracts, migration 0012 without drift, Ruff/Black,
service/storage checks, frontend typecheck/build and disposable cleanup. The recording
clock regression was included in this complete rerun. Requests use a mocked HTTP
transport; no real model quality or performance result is claimed.

21 December 2026, `feat/p11-caption-evidence-references`: the user's live job reached
`captions` after `visual_embeddings` succeeded, then failed on chunk 12/22 because
Qwen returned `"supporting_event_ids": ["0"]` while the supplied events list was empty
and a track had `track_id: 0`. `caption.v2` strengthens the event-reference rules and
the captioner adds one bounded correction request before failing closed. The user's
standing instruction was that the agent does not run tests; only Python syntax
compilation was checked here. Rebuild/retest and the full local gate remain pending.

After the worker was recreated with that code, the retry of the captured `caption.v1`
job corrected the original `["0"]` reply to `[]` and advanced through several chunks,
then failed on chunk 16/22: Qwen wrote "enters" while citing only a `ZONE_EXIT` event
for the same track, and the correction retry repeated that citation. The captioner now
attaches the single supplied matching `ENTRY`/`ZONE_ENTER` or `EXIT`/`ZONE_EXIT` event
for a cited track before validation, and the correction message names the entry/exit
remedy.

On 21 December 2026 the deployment was switched to hosted `gemini-3.5-flash-lite`
through Gemini's OpenAI-compatible endpoint, with `VLM_MAX_OUTPUT_TOKENS=2048` and the
shared baseline moved to `recallcam-baseline/2` with a provider-managed VLM version.
The VLM adapter now accepts the `/v1beta/openai` base and a mocked test covers it; the
user handles live testing, so that test, live Gemini captions, worker recreation and
the full local gate remain pending. Existing failed jobs pin Qwen and need a fresh
Process job to use Gemini.

A fresh Gemini job (`c4888b15…`) then failed at captions chunk 0 with 0 committed
records after two HTTP 200 replies were rejected by caption validation. The previous
build logged only `CaptionOutputError`, so the exact validation reason is not recorded;
chunk 0 supplies four frames, two person tracks and one same-track `ZONE_EXIT` event.
The captioner now accepts Markdown-fenced JSON, adds explicit personal-attribute,
timestamp and fencing remedies to the correction prompt, and logs safe rejection
reasons. Worker reload, retry and the full local gate remain pending at the user's
request.
