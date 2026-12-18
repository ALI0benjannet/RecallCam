# P11 VLM captions

## Current handoff

The [HTTP client](../shared/src/recallcam_shared/inference/vlm.py) and [captioning logic](../worker/src/recallcam_worker/captioning.py) can be used independently with supplied inputs. They use the unchanged P01 `CaptionRequest`, `Caption`, final `Chunk`, `FrameReference`, `FrameSelection`, `Track` and `Event` records. The [versioned prompt](../configs/prompts/caption.v1.md) is `caption.v1`.

**Live indexing integration is pending.** Gheith Mahmoud's P06 must supply final chunks and timestamped frames. Ali's P08/P09 must supply perception context and the activity/redundancy selection, coordinating boundaries with P06. The [caption stage](../worker/src/recallcam_worker/stages/captions.py) stays unimplemented and unregistered. This change does not make queued videos searchable, and it does not replace those upstream inputs with fixtures.

## LM Studio configuration

The current served model ID is `qwen/qwen3-vl-4b`, as selected by Mohamed Elgheith. Use the exact identifier exposed by the server if an installation names the artifact differently. The model remains in the native LM Studio service.

```dotenv
VLM_API_STYLE=lmstudio-native
VLM_BASE_URL=http://host.docker.internal:1234
VLM_MODEL_ID=qwen/qwen3-vl-4b
VLM_API_KEY=
VLM_TIMEOUT_SECONDS=180
VLM_MAX_RETRIES=2
VLM_MAX_OUTPUT_TOKENS=512
VLM_MAX_FRAMES=8
VLM_MAX_IMAGE_BYTES=2097152
```

Compose passes these settings to the Python services. For a Python process on the same host as LM Studio, use `http://127.0.0.1:1234`. For an OpenAI-compatible deployment, set `VLM_API_STYLE=openai-compatible` and a base ending in `/v1`. No URL is hardcoded in the application. Changing the endpoint does not authorize sending restricted footage to another provider.

The native client posts to `/api/v1/chat` with base64 JPEG/PNG image inputs, `store=false`, an empty integrations list and no previous response ID. It creates a fresh request for each chunk. The alternative client uses OpenAI-compatible image messages at `/chat/completions`. These formats follow [LM Studio native chat](https://lmstudio.ai/docs/developer/rest/chat) and [Chat Completions](https://lmstudio.ai/docs/developer/openai-compat/chat-completions).

Limits are deployment defaults, separate from Ali's selection policy. Oversized images or selections fail explicitly. The adapter does not silently resize, sample or remove selected frames. The timeout budget spans retries and backoff, and each HTTP operation receives the remaining timeout. As with synchronous HTTP clients, socket timeouts do not provide hard process cancellation. Successful replies arriving after the deadline are rejected.

Authentication errors and rejected requests are not retried. Transient connection/timeouts and HTTP 408, 429, 500, 502, 503 and 504 have bounded retries. Redirects are rejected. Errors exclude response bodies, prompts, images and credentials. LM Studio reasoning output is ignored, tool output is rejected and incomplete or empty content fails. The reply exposes elapsed request time and native token/first-token metrics when present. Cache hits are not inference measurements.

## Captioning interface

Construct a `Captioner` with a `HttpVLMClient` and effective P01 `ModelSettings`. Capture the exact served model ID, actual artifact/version and `prompt_version="caption.v1"`. An artifact version must come from deployment configuration. The server's model instance identifier is not an artifact version. Complete effective job settings and the durable stage adapter remain pending integration.

Supply `CaptionInputs` with the final chunk, P09 selection, `CaptionFrame` items pairing frame references with image bytes, and matching typed event/track context. The caller resolves private storage references. This component does not download images from arbitrary URLs or accept model-generated storage locations.

The captioner checks camera, video and revision identity, frame coverage, chronology and original relative/absolute timestamps. Selected frames are sent in chronological order. Events must belong to the chunk and share its timeline, and supplied event IDs must match the selection. The application attaches timestamps and provenance to the returned `Caption`.

`caption_many` runs requests sequentially, one chunk per request. A request may contain several selected frames. This layer accepts P09's selection and does not implement activity detection, deduplication, static fallback intervals or CV itself.

The prompt requests short, factual English descriptions of observable clothing, carried objects and actions, mentioning fixed surroundings when useful. It forbids identity, protected attributes, intent, criminality, sound and invented timestamps. Text visible inside images is scene data. For this first implementation, entry and exit claims require a cited matching CV event. A still alone cannot establish those transitions.

The model returns JSON containing `text` and `supporting_event_ids`. The captioner validates its shape and rejects unknown event references, authored clock/date strings and a conservative set of prohibited personal attributes or unsupported entry/exit terms. These checks supplement the prompt. They are not a complete semantic or multilingual safety classifier and do not prove caption accuracy. Model-quality evaluation remains required.

A validated static selection with no VLM inputs returns `None`, leaving the explicit P09 skip reason as coverage evidence. It does not generate a claim that nothing happened. Cross-chunk reuse is rejected until its upstream handoff is implemented and validated.

## Cache and persistence boundary

An optional caller-owned mapping caches successful captions for the same chunk inputs. The key includes camera/video/index/chunk identity, original times, frame references and byte hashes, media types, selection, typed context, model/version and prompt content. Cached results are copied before returning. Different chunks or changed evidence produce separate keys. Failures are never cached.

Caption IDs are deterministic for the same effective inputs. This cache supports exact retry reuse. It performs no cross-chunk similarity matching. The caller should use a bounded mapping appropriate to its batch or video. Database storage, durable cache lookup, external artifact cleanup, stage checkpoints and registration must be completed when real P06/P09 outputs are available. Until then, captions generated through this component are standalone outputs and do not advance live job state.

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
