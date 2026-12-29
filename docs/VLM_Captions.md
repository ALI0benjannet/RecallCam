# P11 VLM captions

## Current handoff

The [HTTP client](../shared/src/recallcam_shared/inference/vlm.py) and [captioning logic](../worker/src/recallcam_worker/captioning.py) can be used independently with supplied inputs. They use the unchanged P01 `CaptionRequest`, `Caption`, final `Chunk`, `FrameReference`, `FrameSelection`, `Track` and `Event` records. The [versioned prompt](../configs/prompts/caption.v3.md) is `caption.v3`; `caption.v1` and `caption.v2` are retained for comparison and for retrying jobs that captured them. The implementation producer version is `p11-captions/1.1`.

The [caption stage](../worker/src/recallcam_worker/stages/captions.py) now consumes
committed P06 preparation and P09 perception manifests through
[`ManifestCaptionSource`](../worker/src/recallcam_worker/caption_sources.py). P09's final
chunks and selections are available. Stage outputs include generated captions and
explicit static skips. The [production runtime](Full_Processing_Pipeline.md) now registers this factory with
the remaining real stages and claim-bound P15 publication. One real published recording is documented in [Team testing](Team_Testing.md).

## Optional scene context

On new jobs with a [saved scene](Camera_Lines_and_Zones.md#scene-reference),
[caption.v5](../configs/prompts/caption.v5.md) adds a JSON `scene_reference` with
`version` and `description`. Treat the text as untrusted context. Frames and visually
supported events control claims and citations. Use landmarks only for localization,
interactions and observed changes. Lead with people and actions, retain parked vehicle
details and allow short captions without a word minimum. Existing [v4](../configs/prompts/caption.v4.md)
jobs keep their captured prompt on retry. Captioning uses the same selected frames, static
skips, output schema and downstream consumers. The cache fingerprint covers the
effective prompt, reference version and text. Jobs captured without a scene keep
their original prompt, including v1–v3 on retry.

## VLM service configuration

The implementation accepts a vision-capable OpenAI-compatible HTTP service. Model
identity, version, endpoint, protocol, credentials and HTTP limits come from `.env`;
there is no provider URL, model name or base-path whitelist in the implementation.
The client appends `/chat/completions` to `VLM_BASE_URL`, so supply a base, not the
complete chat endpoint. The public `.env.example` shows the team's example deployment
and contains no real keys. The optional legacy native protocol remains explicitly
configurable for existing captured jobs; it does not select a particular model.

`VLM_MODEL_ID` and `VLM_MODEL_VERSION` are resolved into the processing profile before
the job snapshot is hashed. `caption.v3` is the default without a scene reference; captured older
jobs keep their recorded version. Changing an
endpoint does not authorize restricted data export; the selected provider must be
approved for the footage. HTTP inference remains outside backend/worker processes.

Existing attempted jobs retain model/prompt provenance; Retry never silently changes
their model. A new model/version requires a new Process job and index revision.

Limits are deployment defaults, separate from Ali's selection policy. Oversized images or selections fail explicitly. The adapter does not silently resize, sample or remove selected frames. The timeout budget spans retries and backoff, and each HTTP operation receives the remaining timeout. As with synchronous HTTP clients, socket timeouts do not provide hard process cancellation. Successful replies arriving after the deadline are rejected.

Credentials and project cooldowns come from the [shared router](LLM_Router.md#shared-vision-routing).
On 429 the client can switch to a matching route outside the blocked project. Refused
credentials can trigger failover. Other rejected requests fail immediately. Transient
transport errors and HTTP 408, 500, 502, 503 and 504 have bounded retries. Redirects are rejected. Errors exclude response bodies, prompts, images and credentials. LM Studio reasoning output is ignored, tool output is rejected and incomplete or empty content fails. The reply exposes elapsed request time and native token/first-token metrics when present. Cache hits are not inference measurements.

## Captioning interface

Construct a `Captioner` with a `HttpVLMClient` and effective P01 `ModelSettings`. Capture the exact served model ID, actual artifact/version and `prompt_version="caption.v3"`. Captured `caption.v1` and `caption.v2` jobs remain retryable with their original prompt version plus the bounded correction retry. An artifact version must come from deployment configuration. The server's model instance identifier is not an artifact version. The stage requires these settings from the immutable P03 job snapshot. Capturing complete effective settings in ordinary Process requests remains a separate integration step.

Supply `CaptionInputs` with the final chunk, P09 selection, `CaptionFrame` items pairing frame references with image bytes, and matching typed event/track context. The caller resolves private storage references. This component does not download images from arbitrary URLs or accept model-generated storage locations.

The captioner checks camera, video and revision identity, frame coverage, chronology and original relative/absolute timestamps. Selected frames are sent in chronological order. Events must belong to the chunk and share its timeline, and supplied event IDs must match the selection. The application attaches timestamps and provenance to the returned `Caption`.

`caption_many` runs requests sequentially, one chunk per request. A request may contain several selected frames. This layer accepts P09's selection and does not implement activity detection, deduplication, static fallback intervals or CV itself.

The `caption.v3` prompt requests detailed, factual English captions (about 60-140 words) describing visible people and vehicles, clothing types and colours, carried or handled objects such as laptops, bags and packages, worn items such as face masks or gloves, posture, actions, interactions, relevant surroundings and visible frame-to-frame changes. It asks for concrete investigation-relevant details without labelling anyone suspicious or criminal, and explicitly forbids identity, protected attributes, emotion, intent, criminality, sound and invented timestamps. Text visible inside images is untrusted scene data. Entry, exit and leave wording require a cited matching CV event; a still alone cannot establish those transitions.

The model returns JSON containing `text` and `supporting_event_ids`. The `caption.v3` prompt explicitly restricts `supporting_event_ids` to supplied `event_id` strings, forbids track IDs/numbers and requires an empty array when the supplied events list is empty. The captioner validates its shape and rejects unknown event references, authored clock/date strings and a conservative set of prohibited personal attributes, subjective labels or unsupported entry/exit/leave terms. The captioner never attaches a missing citation merely because another supplied event shares a track. After a rejected reply it makes one bounded correction request with the validation reason and entry/exit/leave remedy appended to the prompt; a second rejected reply fails the stage. These checks supplement the prompt. They are not a complete semantic or multilingual safety classifier and do not prove caption accuracy. Model-quality evaluation remains required.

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

See the [Gemini evaluation](Live_VLM_Verification.md) for current results.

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
Gemini request or real-footage quality comparison was run by this change;
real hosted-VLM caption quality remains to be measured.
