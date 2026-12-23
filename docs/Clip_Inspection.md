# R10 clip inspection

Owner: Mohamed Elgheith. Status: partial. The standalone inspector and its R09
compatibility are implemented, with a [private-original frame source](Private_Frame_Loading.md).
The `inspect.v3` prompt and application validation enforce temporal-evidence abstention:
a decisive temporal claim needs at least two supplied and two distinct supporting frames.
The v3 prompt also asks for detailed, objective visual observations of clothing, carried
objects, worn items, interactions, scene details and visible changes.
Live retrieval and systematic model-quality evaluation remain pending. A
[local Qwen smoke check](Live_VLM_Verification.md) verifies real inference and records
the earlier temporal-abstention and lexical-filter issues. No public inspection endpoint
or live tool registration is added by this feature.

## Purpose and boundary

The cahier des charges describes `inspect_clip` as a query-time VLM check of candidate
evidence, for example checking whether a backpack is red. This is separate from P11's
worker captioning. R10 runs in the backend's online query workflow and reuses the
[P11 HTTP adapter](VLM_Captions.md); neither component loads model weights.

[`VLMClipInspector`](../backend/src/recallcam_backend/query/inspection.py) implements
the existing [`ClipInspector`](../backend/src/recallcam_backend/query/tools/ports.py)
port without changing the frozen processing contracts or the answer contract (1.0).
It does not search footage, authorize a user or generate a final answer.

## Inputs and checks

The caller supplies an already authorized `EvidenceItem`, the original user question,
an inspection focus and the remaining query time budget. A trusted application
`ClipFrameSource` supplies a bounded selection of `InspectionFrame` records, each
containing a P01 `FrameReference` and JPEG/PNG bytes. The inspector never accepts a
model-selected URL or local filesystem path.

- Evidence and frame records are revalidated, including objects made with unchecked
  Pydantic copy helpers. Video, camera and index revision must match the candidate.
- Frames must lie inside the half-open candidate interval, with consistent original
  absolute/relative timestamps. Duplicate frame IDs or timestamps are rejected.
- Frames are ordered chronologically. Empty or excessive selections fail explicitly;
  they are not silently truncated. The default cap is eight frames, further limited
  by `VLM_MAX_FRAMES`. Clips are limited to 150 seconds, with an optional lower
  application limit. These are implementation bounds, not specification requirements.
- Image signatures and byte limits use the shared adapter's checks. Questions and
  focus text are bounded and pass the existing R02 sensitive-attribute filter;
  returned observations pass it again.
- The original question and focus remain separate JSON fields in the prompt. Frame
  offsets are calculated by the application. Captions, storage keys, credentials
  and arbitrary camera instructions are not sent as context.

The [`inspect.v3` prompt](../configs/prompts/inspect.v3.md) requests detailed factual
observations (normally 50-140 words) of relevant people, garments and colours, carried
or handled objects, worn items such as face masks or gloves, posture, actions,
interactions, vehicles, scene details and visible before/after changes. It classifies
`claim_kind` as `static` or `temporal`, distinguishes support, contradiction and
uncertainty, and requires the observation to say what it checked and what was visible,
including limitations. Static hypotheses are directly visible in one view; temporal
hypotheses (entry, exit, crossing, movement, transfer, picking up, stopping, dwelling or
another action/change) require a visible before/after comparison. The prompt forbids
treating absence in sampled views as proof of absence or answering false merely because
temporal evidence is missing. It also rejects identity inference, protected attributes,
subjective labels such as suspicious or criminal, invented timestamps and archive-wide
counts. These instructions and the existing lexical filter are safeguards; they do not
prove semantic faithfulness or complete protection against prompt injection. Real
accuracy, multilingual behavior and adversarial checks remain evaluation work.
[`inspect.v1.md`](../configs/prompts/inspect.v1.md) and
[`inspect.v2.md`](../configs/prompts/inspect.v2.md) remain historical prompt versions;
each result records the version that ran (`inspect.v3`,
producer `r10-inspection/1.2`).

## Output and failures

The VLM must return exactly `text`, `claim_kind` (`static` or `temporal`),
`supports_question` (strict boolean or null), and `supporting_frames` (unique, valid
1-based image numbers). A true or false decision needs supporting frames; uncertainty
can have none. Invalid JSON, unknown fields, an unknown `claim_kind`, invalid frame
numbers and a mismatched served model fail as `ToolError`.

Application validation enforces the temporal evidence requirement even if the model
ignores its prompt: when `claim_kind` is `temporal` and `supports_question` is true or
false, fewer than two supplied frames or fewer than two distinct supporting frames
returns `supports_question=null` (abstention) while preserving the factual observation
text and cited evidence. A single still therefore cannot become a false entry/exit
decision. A static hypothesis can still be decided from one clearly visible frame.

`InspectionResult` is an R09-compatible `Observation` with application-owned model,
prompt and producer versions, validated `claim_kind`, all inspected frame references,
cited frame references and elapsed time. Timestamps come from those references. These
details are returned to the direct caller; R09 currently forwards only the observation
and tri-state decision. Durable inspection provenance and query audit integration remain
R13 work with Ons. No confidence score is invented, and VLM output does not replace SQL
counts or grounding.

Storage and decoding adapters must normalize their expected failures to `ToolError`.
HTTP errors are translated to safe classified tool errors. Failure is never a false
decision or an empty successful search. There is no cache or repeated-frame benchmark.

## Time and configuration

The caller owns and closes a reusable `HttpVLMClient`. Existing `VLM_*` configuration
controls protocol, URL, model, key, image limits, output tokens and retries. The model
ID is deployment-configured; the shared baseline uses `gemini-3.5-flash-lite`. Frame
staging and resolution are configurable through the [private loader settings](Private_Frame_Loading.md#bounded-decoding).

Frame loading receives the remaining budget. R10 subtracts time spent loading and
validating frames before calling the VLM. The adapter accepts optional per-call
`timeout_seconds`, capped at `VLM_TIMEOUT_SECONDS`, without mutating shared settings.
Retries and backoff use the same deadline, and late results are rejected.

HTTPX applies timeouts per network phase/inactivity; this is not a hard cancellation
of a remote server's inference. An uncooperative frame adapter or slow streaming
response can overrun wall time before control returns. The frame adapter must bound
its own operations. Strict cancellation/concurrency and shared-server contention with
worker captioning need separate integration measurements.

## Handoff to Ons and Boutheina

After R03–R05 supply real authorized candidates, Ons can bind the
[private frame adapter](Private_Frame_Loading.md#wiring-and-authorization) to the caller
and plan, and provide an inspector through the existing R09 dependency:

```python
inspector = VLMClipInspector(http_vlm_client, frame_source)
# Supply inspector=inspector when constructing the per-question Toolkit.
# The HTTP client's owner closes it after its intended service/request lifetime.
```

R09 checks publication, access and time scope before inspection and rechecks the result
afterward. If the clip becomes unavailable during inference, both the observation and
evidence are withheld. The inspector alone must never be exposed as an authorization
bypass. A configured external endpoint does not authorize sending restricted footage.

Missing live handoffs:

- Boutheina, R03–R05: real retrieval adapters and authorized candidate evidence, backed
  by Gheith Mahmoud's P10/P13 indexes and P14 validation plus P15 activation.
- Application integration: the private-original frame source is implemented; bind it
  to actual per-question callers/plans when registering live tools. Retained-frame
  optimization is separate future work.
- A reachable, permitted VLM service in each deployment and actual quality evaluation.
  [Local LM Studio inference is now checked](Live_VLM_Verification.md); quality issues remain.

Until these exist, the query route remains unavailable and no fixture replaces live
retrieval. The inspector is usable independently with explicitly supplied test evidence.

## Verification

Focused synthetic evidence and mocked HTTP tests cover both protocols, original-question
preservation, chronology and provenance, invalid output types/references, frame limits,
foreign revisions, timestamp mismatches, invalid images, sensitive text, deadlines,
provider failures and R09 revocation before/during inference. P11 regression checks
also run. No real footage, model inference, live search or model benchmark was used
in those inspector checks; the real-footage loader follow-up is recorded separately.

18 December 2026, on `feat/r10-clip-inspector` based on main `a93e860`:

- 43 inspector cases passed with synthetic frame records, signature-only test images
  and mocked HTTP. The focused inspector, HTTP, R09 and P11 suite passed 117 tests.
- `python3 scripts/check.py` passed on macOS ARM64: 686 tests with disposable PostgreSQL
  and Redis, all 37 frozen contracts, migrations through 0008 without schema drift,
  Ruff, Black, frontend typechecking/production build, infrastructure checks including
  private storage round trip, and disposable stack cleanup.
- Changed documentation links resolve and `git diff --check` passes. No schema bundle,
  dependency, environment variable or migration changes were needed.

These earlier results validate the inspector with fixtures. Private-original loading
is covered by the [follow-up guide](Private_Frame_Loading.md). Live retrieval registration,
systematic semantic accuracy and performance remain pending. Real local inference
was subsequently checked in the [18 December smoke run](Live_VLM_Verification.md).
Those earlier fixture checks did not use the development database or a live model.

23 December 2026, on `feat/r10-temporal-inspection` based on main `22c94f1`:

- `inspect.v2` and application-enforced temporal evidence validation were added. Mocked
  regression cases cover the single-still entry question, temporal decisions citing fewer
  than two frames, valid two-frame temporal evidence and unchanged static single-frame
  decisions.
- `python3 scripts/check.py` passed on macOS ARM64: 1,443 Python tests passed, 3 skipped;
  10 frontend tests; all 37 frozen contracts; migrations through 0016 and schema drift;
  Ruff, Black, frontend typechecking/production build, deployment checks and disposable
  stack cleanup passed.
- No real model run, live retrieval candidate or footage quality benchmark was exercised
  by this change. [Qwen remeasurement](Live_VLM_Verification.md#follow-up-implementation)
  and real candidate invocation remain pending.

23 December 2026, on `feat/p11-r10-frontier-vlm-prompts` based on main `22c94f1`
(with the R10 temporal-inspection commit included):

- `inspect.v3` adds detailed, objective evidence instructions (clothing, carried items,
  worn items such as face masks and gloves, interactions, scene details, visible changes
  and limitations) while preserving static/temporal classification, the two-frame
  temporal abstention rule and the sensitive/subjective-label protections. Producer
  version is `r10-inspection/1.2`.
- Mocked tests cover the new prompt guards and verify that a detailed face-mask/laptop
  observation passes the current R02 lexical filter in the inspector path. Broader
  false-positive and adversarial filter evaluation remains with R02/R16.
- `python3 scripts/check.py` passed on macOS ARM64: **1,451 Python tests passed,
  3 skipped; 10 frontend tests; all 37 frozen contracts; migrations through 0016 and
  schema drift; Ruff, Black, frontend typechecking/production build, deployment checks
  and disposable stack cleanup**.
- No real Gemini/Qwen request, live retrieval candidate or footage quality benchmark was
  run by this change. Hosted-model remeasurement and real candidate invocation remain
  pending.
