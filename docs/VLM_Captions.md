# P11 VLM captions

## Current handoff

The [HTTP client](../shared/src/recallcam_shared/inference/vlm.py) and [captioning logic](../worker/src/recallcam_worker/captioning.py) can be used independently with supplied inputs. They use the unchanged P01 `CaptionRequest`, `Caption`, final `Chunk`, `FrameReference`, `FrameSelection`, `Track` and `Event` records. The [versioned prompt](../configs/prompts/caption.v4.md) is `caption.v4`; `caption.v1`, `caption.v2` and `caption.v3` are retained for comparison and for retrying jobs that captured them. The implementation producer version is `p11-captions/1.1`.

The [caption stage](../worker/src/recallcam_worker/stages/captions.py) now consumes
committed P06 preparation and P09 perception manifests through
[`ManifestCaptionSource`](../worker/src/recallcam_worker/caption_sources.py). P09's final
chunks and selections are available. Stage outputs include generated captions and
explicit static skips. The [production runtime](Full_Processing_Pipeline.md) now registers this factory with
the remaining real stages and claim-bound P15 publication. One real published recording is documented in [Team testing](Team_Testing.md).

## VLM service configuration

The implementation accepts a vision-capable OpenAI-compatible HTTP service. Model
identity, version, endpoint, protocol, credentials and HTTP limits come from `.env`;
there is no provider URL, model name or base-path whitelist in the implementation.
The client appends `/chat/completions` to `VLM_BASE_URL`, so supply a base, not the
complete chat endpoint. The public `.env.example` shows the team's example deployment
and contains no real keys. The optional legacy native protocol remains explicitly
configurable for existing captured jobs; it does not select a particular model.

`VLM_MODEL_ID` and `VLM_MODEL_VERSION` are resolved into the processing profile before
the job snapshot is hashed. `caption.v4` is the shared prompt policy; captured older
jobs keep their recorded version. Changing an
endpoint does not authorize restricted data export; the selected provider must be
approved for the footage. HTTP inference remains outside backend/worker processes.

Existing attempted jobs retain model/prompt provenance; Retry never silently changes
their model. A new model/version requires a new Process job and index revision.

Limits are deployment defaults, separate from Ali's selection policy. Oversized images or selections fail explicitly. The adapter does not silently resize, sample or remove selected frames. The timeout budget spans retries and backoff, and each HTTP operation receives the remaining timeout. As with synchronous HTTP clients, socket timeouts do not provide hard process cancellation. Successful replies arriving after the deadline are rejected.

Authentication errors and rejected requests are not retried. Transient connection/timeouts and HTTP 408, 429, 500, 502, 503 and 504 have bounded retries. Redirects are rejected. Errors exclude response bodies, prompts, images and credentials. LM Studio reasoning output is ignored, tool output is rejected and incomplete or empty content fails. The reply exposes elapsed request time and native token/first-token metrics when present. Cache hits are not inference measurements.

## Captioning interface

Construct a `Captioner` with a `HttpVLMClient` and effective P01 `ModelSettings`. Capture the exact served model ID, actual artifact/version and `prompt_version="caption.v4"`. Captured `caption.v1`, `caption.v2` and `caption.v3` jobs remain retryable with their original prompt version plus the bounded correction retry. An artifact version must come from deployment configuration. The server's model instance identifier is not an artifact version. The stage requires these settings from the immutable P03 job snapshot. Capturing complete effective settings in ordinary Process requests remains a separate integration step.

Supply `CaptionInputs` with the final chunk, P09 selection, `CaptionFrame` items pairing frame references with image bytes, and matching typed event/track context. The caller resolves private storage references. This component does not download images from arbitrary URLs or accept model-generated storage locations.

The captioner checks camera, video and revision identity, frame coverage, chronology and original relative/absolute timestamps. Selected frames are sent in chronological order. Events must belong to the chunk and share its timeline, and supplied event IDs must match the selection. The application attaches timestamps and provenance to the returned `Caption`.

`caption_many` runs requests sequentially, one chunk per request. A request may contain several selected frames. This layer accepts P09's selection and does not implement activity detection, deduplication, static fallback intervals or CV itself.

The `caption.v4` prompt requests detailed, factual English captions (about 60-140 words) describing visible people and vehicles, clothing types and colours, carried or handled objects such as laptops, bags and packages, worn items such as face masks or gloves, posture, actions, interactions, relevant surroundings and visible frame-to-frame changes. It asks for concrete investigation-relevant details without labelling anyone suspicious or criminal, and explicitly forbids identity, protected attributes, emotion, intent, criminality, sound and invented timestamps. Text visible inside images is untrusted scene data. Actual entry/exit claims require a cited matching CV event; location phrases such as “near the exit” and object placement such as “leaves a bag on the floor” do not. A still alone cannot establish a transition.

The model returns JSON containing `text` and `supporting_event_ids`. The `caption.v4` prompt explicitly restricts `supporting_event_ids` to supplied `event_id` strings, forbids track IDs/numbers and requires an empty array when the supplied events list is empty. The captioner validates its shape and rejects unknown event references, authored clock/date strings and a conservative set of prohibited personal attributes, subjective labels or unsupported entry/exit claims using conservative lexical guards with location/object-placement exceptions. The captioner never attaches a missing citation merely because another supplied event shares a track. After a rejected reply it makes one bounded correction request with the validation reason, a claim-specific remedy and up to 2000 characters of the previous rejected response, JSON-quoted and explicitly labelled untrusted output to revise, appended to the prompt; a second rejected reply fails the stage. These checks supplement the prompt. They are not a complete semantic or multilingual safety classifier and do not prove caption accuracy. Model-quality evaluation remains required.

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

The later successful real recording is documented with its database validation and
publication receipt in [Team testing](Team_Testing.md). Earlier output failures and
provider migration are preserved in [troubleshooting history](Processing_Troubleshooting_History.md).
The consolidated release retains strict citation validation, fenced-JSON parsing,
one correction opportunity and safe errors. The local validation result is recorded
in the team-testing guide; rendered UI/new-provider quality remain separate checks.

23 December 2026, on `feat/p11-r10-frontier-vlm-prompts` based on main `22c94f1`
(with the R10 temporal-inspection commit included): `caption.v3` adds a detailed
frontier-VLM caption prompt covering people, vehicles, clothing types and colours,
carried and handled objects, worn items, posture, interactions, relevant surroundings
and visible changes. It forbids subjective or criminal labels and protected attributes
while asking for concrete investigation-relevant observations. `caption.v1` and
`caption.v2` remain supported for captured jobs; the producer is `p11-captions/1.1`.
Deterministic validation now also rejects subjective labels and broader protected
attributes and checks entry/leave wording against cited events. Mocked tests cover
prompt guards, correction compatibility across all three versions, and detailed
face-mask/laptop captions. The full local gate passed: **1,451 Python tests passed,
3 skipped; 10 frontend tests; all 37 frozen contracts; migrations through 0016 without
drift; Ruff/Black, frontend typecheck/build and disposable cleanup**. No live
Gemini/Qwen request or real-footage quality comparison was run by this change;
real hosted-VLM caption quality remains to be measured.


## Entry/exit wording repair (P11)

The MEVID failures returned successful HTTP replies, then stopped with `Exit needs a
cited exit event.` The three inspected failing chunks had no supplied events. That
alone is valid: structured EXIT events describe configured-line crossings, while
ordinary captions can locate someone near an exit or describe visible movement.
Diagnostic replays of the G419/G421 inputs passed without changing the jobs; original
rejected text was not stored, so their exact wording could not be recovered.

`caption.v4` explicitly permits entry/exit location nouns and object-placement uses
of leave, distinguishes disappearance from a geometry-confirmed crossing, and keeps
matching CV evidence mandatory for actual entry/exit assertions. The validator masks
only recognised location/object phrases before checking the remaining prose, so
“near the exit, a person exits” still requires an EXIT/ZONE_EXIT citation. This is a
bounded English heuristic, not a complete semantic parser: wording outside its
recognised patterns may still require correction, and passing it does not prove a
claim's subject or visual truth. Existing ID, privacy, timeline and JSON checks stay
in place. No automatic citations, skipped failures or invented counts are introduced.

The baseline/example profiles select v4 for new Process requests. Older attempted
jobs retain v1/v2/v3 and their checkpoints/cache provenance; the updated validator
and bounded correction also apply to them. Changing the prompt does not silently
rewrite a captured job or regenerate committed captions. No environment variables,
model/provider settings, dependencies, shared schemas or migrations change. A worker
restart is needed to load changed Python code; none was performed for this change.

Verification: focused caption/stage checks initially passed 57 tests with 19
database-dependent skips; the final full `python scripts/check.py` gate passed
**1,769 Python tests, 3 skips; 11 frontend tests; all 37 contracts; migration/schema
checks, Ruff/Black, TypeScript, production build, service/storage checks and cleanup**.
The full gate includes the additional leaving and bounded-correction regressions and
the database-dependent stage checks. Inference was mocked; no browser use or
post-change real VLM inference was performed.
