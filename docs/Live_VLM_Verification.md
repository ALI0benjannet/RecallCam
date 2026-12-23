# P11 / R10 local Qwen smoke check

18 December 2026; Mohamed Elgheith; `feat/r10-live-qwen-verification`, based on main
`9e7ba05`. Real HTTP/component verification on a few samples, not live retrieval,
worker integration, a quality benchmark or an independent speed benchmark.

## Setup and scope

The initial GET to `http://127.0.0.1:1234/api/v1/models` was refused. LM Studio was
open but its HTTP server was stopped. After inspecting that state, the installed CLI
started it with `lms server start --port 1234 --bind 127.0.0.1`. LAN access, CORS and
authentication settings were unchanged. All model tests used HTTP from the actual
backend container through configured `host.docker.internal`; no external provider
received footage. The server/model are left available for further local work.

Discovery: `qwen/qwen3-vl-4b`, variant `qwen/qwen3-vl-4b@4bit`, MLX four-bit with vision.
Initially no instance was loaded; JIT loading created one with 8192 context tokens and
parallel capacity four. Our requests were sequential. The host reports Apple M1 Pro
and 17,179,869,184 RAM bytes (16 GiB). No immutable weights revision/checksum was
captured; test model provenance explicitly says `unverified-local-mlx-4bit`.

Existing CITIC capture1 `HallSeg.mp4` (30–34 and 40–44 source seconds) and
`HallWide.mp4` (60–64 seconds) were copied through host temporary storage into private
container scratch, avoiding a Downloads bind mount. The real `PrivateClipFrameSource`
checked hashes/probed metadata, extracted actual source timestamps and resized PNGs
to a 480-pixel longest edge: HallSeg 480 × 384, HallWide 480 × 270. Extraction scratch
was empty after each run. Originals were preserved; no footage/frames are committed.

Test-only resolver/storage adapters supplied copied files, synthetic IDs and a labelled
synthetic 2000-01-01 recording clock. No application database writes, uploads, published
revisions, real retrieval candidates, CV events or P09 selections were created. P11
received manually selected test chunks/frames. Real S3/publication authorization has
separate checks in [Private frame loading](Private_Frame_Loading.md).

The real `HttpVLMClient`, `Captioner` and `VLMClipInspector` used unchanged `caption.v1`
and `inspect.v1`, temperature zero, 512 maximum output tokens, 180-second budgets,
retries disabled and no application caption cache.

## Observed requests

HTTP elapsed includes upload, provider work and response transfer. Wall time also
includes frame preparation and validation. TTFT and tokens/s are native server stats.

| Request | Images | HTTP seconds | Wall seconds | TTFT seconds | Output tokens/s | Outcome |
| --- | --- | --- | --- | --- | --- | --- |
| First P11 caption, model initially unloaded | 1 | 35.04 | 35.84 | 5.25 | 52.15 | Caption accepted; includes JIT loading |
| R10 door-entry question, warm | 1 | 3.55 | 3.84 | 2.41 | 42.83 | Contract accepted; semantic abstention failed |
| P11 wider lobby caption, warm | 4 | 4.88 | 5.78 | 3.74 | 48.65 | Caption accepted |
| R10 general clothing observation, warm | 4 | 6.85 | 7.81 | 5.26 | 44.08 | Valid response withheld by lexical filter |
| P11 distinct source frame at 40 s, warm | 1 | 3.25 | 3.61 | 2.07 | 47.90 | Caption accepted |
| R10 blue-trousers question, warm | 4 | 6.70 | 7.47 | 5.79 | 37.59 | True; cites source frames 30, 31, 32, 33 s |
| R10 red-trousers question, warm | 4 | 2.24 | 2.96 | 1.53 | 41.14 | False; observation says blue, cites frame 30 s |

Seven real HTTP responses parsed. One additional initial clothing case never reached
the model because its focus included the negated instruction `do not infer ... identity`.
The existing keyword filter rejects that term. We corrected the test focus to the
visible clothing detail without changing/disabling the filter. This pre-inference
rejection is excluded from timing comparisons.

Example accepted P11 caption: “A person wearing a dark t-shirt, blue pants, and a face
mask stands near a glass door, holding a phone in their hands.” The focused R10 cases
returned “The person is wearing blue trousers.” No identity recognition was requested.

Some inspection images were reused and provider prefix/image caching was not controlled.
Background workloads were not isolated. Do not average these as independent per-image
benchmarks, divide a multi-frame caption into independent image latencies, infer linear
batch speedup or extrapolate whole-video processing time. Accuracy was not measured.

## Findings that remain open

1. **R10 temporal abstention:** with only one still, Qwen answered false to whether the
   person entered through the glass doors, citing the current position and absence of
   crossing evidence. The required result for these insufficient observations is null.
   JSON/frame references were valid, so the inspector accepted it. Schema checks and
   the prompt do not ensure semantic abstention. Mohamed Elgheith must improve/evaluate
   R10 handling; Ons's R09/R11 integration must not assume this smoke proves reliability.
2. **Benign observation filtered:** the general clothing response correctly described a
   dark top and blue trousers, but also said `face mask`. R02's `face` lexical rule
   classified that as identification, and R10 withheld the observation. Boutheina owns
   R02/R16 filter/evaluation coordination: add this and the negated-focus case to the
   false-positive set while preserving refusal of actual identification requests.
   No safeguard was loosened here.

These findings need regression/evaluation cases and measured fixes. No application
code, prompts, contracts, permissions, model settings or live registrations changed
by that 18 December smoke check.

## Follow-up implementation

23 December 2026: R10 added `inspect.v2` and application validation in
[clip inspection](Clip_Inspection.md#output-and-failures). A decisive temporal claim now
requires at least two supplied and two distinct supporting frames; otherwise the
inspector returns `supports_question=null` abstention instead of accepting the model's
false decision. Mocked regression cases cover the single-still entry question, temporal
decisions with only one cited frame, valid two-frame temporal evidence and unchanged
static single-frame decisions. This does not alter the historical smoke result and no
new real model run was measured by this follow-up; remeasuring Qwen on these cases
remains pending. A later 23 December change added the detailed-evidence `inspect.v3`
prompt (temporal validation retained); see [clip inspection](Clip_Inspection.md#verification).

## Readiness and verification limits

Local VLM reachability is now verified. P11 still needs Gheith Mahmoud's P06 final
chunks/frames and Ali's P08/P09 selected frames/context. R10 still needs Boutheina's
real R03–R05 candidates, Ons's per-question R09 wiring and the quality work above.
P15/P14 publication and actual processing remain unchanged.

This documentation-only change updates verification/status. Link/content checks ran;
the prior 746-test gate at `9e7ba05` was not rerun and does not establish model quality.
The one-off harness and media are outside the repository and are not redistributed.
