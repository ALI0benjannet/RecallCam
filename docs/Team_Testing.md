# Team testing baseline (R18)

This consolidation starts from main `7d3d973` on `feat/r18-team-testing`. It integrates
the caption fixes, conversation layout and manual/inference-driven model health.
Mohamed Elgheith requested publication to main so each teammate can test locally.

## Successful real recording

A read-only database inspection confirms:

| Field | Observed value |
| --- | --- |
| Recording | `HallWide.mp4`, 163.776 seconds, `Africa/Tunis` |
| Video | `9ee7eec7-1d90-47f3-a36d-c40a9b9fb199` |
| Job | `c4888b15-96cc-4e26-a0ab-2ece0d20c86e` · `succeeded` |
| Published revision | `2c6a6deb-78a7-4586-b73e-da35a1303f1b` · `published` |
| Latest attempt timestamps | 21 Dec 2026, 15:42:08.767484–15:48:32.399855 UTC |
| Prepare | 82/82 frame references |
| Perception | 819/819 CV frames |
| Visual embeddings / captions | 21/21 chunks each |
| Summaries | 3/3 summaries |
| Text indexes | 24/24 records |
| Finalization | 1/1; all nine P14 checks true, no validation errors |

The publication pointer matches this exact revision. The latest-attempt timestamps
span approximately 6m24s; retries/checkpoint reuse mean this is not a clean throughput
benchmark. The captured model/prompt were the then-selected hosted VLM and `caption.v2`.
The immutable job snapshot retains the exact model identity/version. The user reports
that questions through the running chat answered successfully; question scenarios,
evidence correctness and retrieval accuracy were not independently measured.

There were zero failed jobs in the inspected database, so no experimental records,
artifacts or recordings were deleted. The successful recording and current index
remain intact. Existing worker cleanup continues to own superseded/deleting revisions;
no direct SQL/object-store purge or volume reset is part of this consolidation.

## Current application behavior

- The wider conversation has a question-only composer. Camera, period and required
  purpose sit above evidence on the right; small screens use collapsible context.
- Each response exposes actual public tool/progress activity in a disclosure, never
  private reasoning or raw provider payloads. Questions remain independent.
- Model status is last observed. Explicit tiny probes and actual inference outcomes
  update it. Passive page polling reads app state without model requests.
- VLM/LLM endpoints, IDs and versions come from `.env`. The OpenAI-compatible VLM
  accepts arbitrary base paths; no provider/model name is selected by implementation.
  The legacy native protocol remains an explicit optional adapter for old snapshots.
- Prompt versions, CV/embedding pins and pipeline policy stay in the shared profile.
  Environment references are resolved before hashing the job configuration. Existing
  attempted/published jobs keep their captured values and are never rewritten.
- Invalid event IDs, unsupported entry/exit claims and personal-attribute/timestamp
  violations still fail closed after one correction opportunity. No guessed citation
  is attached merely because another event shares a track.

## Teammate setup

1. Pull main and copy `.env.example` to a private `.env` if one does not exist. Preserve
   existing credentials. Supply private database/storage/JWT keys and model credentials.
2. Configure `VLM_BASE_URL`, `VLM_API_STYLE`, `VLM_MODEL_ID`, `VLM_MODEL_VERSION`, and the
   equivalent `LLM_*` values. The committed example shows the current team deployment;
   the implementation does not depend on that example provider or model.
3. Router routes inherit `LLM_BASE_URL`/`LLM_MODEL_ID`, with explicit per-route overrides.
   Configure `LLM_QUOTA_TIMEZONE` for the provider's daily quota reset, independently of
   camera timezones. Shared-project keys retain shared cooldown accounting.
4. Use the normal Compose entry point. After environment changes, recreate backend and
   worker (`docker compose up -d --force-recreate backend worker`). Source-only frontend
   changes use the existing mount/reload. Rebuild images after dependency changes.
5. Each local database starts with its own users, cameras, geometry, recordings and
   indexes. Use the same footage release for comparable team results; do not distribute
   a developer's `.env`, database volume or recordings through Git.
6. Upload, explicitly Process, wait for successful publication, then ask questions and
   inspect actual timestamps/clips. Optional dense-query encoder/grounding HTTP services
   still need deployment configuration; no-index/unavailable tools must remain truthful.

## Chat date regression

The question “did anyone happen to be spoted by the cameras today ?” produced
`NOT_FOUND` despite a published recording from 21 December 2026. Read-only query
logs showed that the planner omitted the period and the answer agent called tools
with 28 September 2023. Those calls therefore did not search the available recording.
The planner now retains explicit “today” when the model omits it, resolving against
the request clock and camera timezone. `answer_agent.v0.4` requires the resolved
period and forbids invented dates. Three language regressions cover this omission;
the exact live question has not been rerun after the change.

The toolkit also preserves revocation failures after an index has been observed.
Only a genuinely unindexed scope gets the normal `no_index` result; deletion or
revocation during a request remains an error.

## Verification limits

The original successful recording and chat test predate the provider-neutral cleanup,
manual-health merge and restored layout. The full local validation gate passed on 21 December 2026: 1,296 tests passed,
3 skipped, with lint/format, contracts, migrations, disposable service checks,
frontend typechecking/production build and cleanup successful. No new
real-model calls, recording jobs or app restarts were initiated by the cleanup.
Rendered desktop/mobile review and new-provider compatibility remain team acceptance.
Outstanding router concurrency/per-call deadline findings stay with Ons (R08).

## HallSeg validation boundary failure

A new HallSeg run was correctly withheld from publication because a CV track extended
64 ms beyond its 172.736-second source. The other eight validation checks passed.
The [producer correction and recovery guidance](Perception_Timeline_Bounds.md) caps
track/duration-event support and preserves strict validation. The failed outputs were
not edited or re-enqueued.

## Browser speech dictation verification

Implemented on `feat/frontend-speech-to-text` from main `efb274b` (31 December 2026).
The live-investigation composer microphone uses a dedicated client-side Web Worker with
`@huggingface/transformers@4.4.0` (`automatic-speech-recognition`): multilingual
`onnx-community/whisper-base` by default and `Xenova/whisper-tiny` as fallback, with
quantized weights (q4 WebGPU, q8 WASM), WebGPU-to-WASM CPU fallback, lazy model reuse
and browser cache storage. Microphone audio is converted to mono 16 kHz PCM, silent
chunks are skipped, and 4-second rolling chunks with a 1-second overlap run one
inference at a time. `WhisperTextStreamer` streams generated tokens into a temporary
live-transcript preview; overlap-word deduplication applies to both the preview and the
final text appended to the existing editable question draft. A compact microphone
language selector explicitly passes `en`, `fr` or `ar` to each Whisper chunk (English
by default), avoiding Transformers.js's implicit English fallback. No audio leaves the
browser and no backend, worker, container, pipeline or endpoint changes were made.

Typed Node tests cover resampling, silence gating, transcript deduplication in English,
French and Arabic, streamed preview and final commit handling, draft append/limits,
sequential chunk scheduling, model/device fallback ordering and microphone errors (30
frontend tests total). Follow-up token streaming on `feat/frontend-speech-streaming`
from main `80782cc` passed the full local gate: 1,832 Python tests passed, 3 skipped; 30
frontend tests, TypeScript typecheck, Python lint/format, frozen contracts,
migrations/schema drift, container and storage checks, frontend production build and
disposable cleanup passed. A browser runtime check earlier found an `Illegal invocation`
when probing `AudioContext.prototype.audioWorklet`; support detection now checks
`window.AudioWorkletNode`. Real microphone capture, token streaming, first-use model
download/transcription, WebGPU/WASM fallback and rendered mobile/desktop review in a
browser remain pending manual acceptance.
