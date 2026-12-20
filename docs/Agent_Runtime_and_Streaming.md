# R08-R12: agreed agent SDK and streaming chat

Decision: 18 December 2026. Mohamed Elgheith confirmed agreement with the teammates
working on these features. **Use the OpenAI Agents SDK for Python for the online
answering agent and deliver progressively streamed answers with tool activity cards.**
**Implemented on 19 December 2026 (Ons), with scripted models only;** see
[Implementation status](#implementation-status). R08/R09/R11/R12/R13 stay partial
until a real model, index and footage are used. Ownership stays with Ons;
coordinate shared query/answer/stream contracts with Boutheina (R01). The source
specification, evidence requirements and backend/worker boundaries remain authoritative.

## SDK and application boundary

- Use the `openai-agents` package (`agents` imports). The OpenAI Python HTTP client
  alone does not implement the chosen agent runtime. R08 should use the SDK's agent,
  tool and runner abstractions, including `Runner.run_streamed` for streamed execution.
- Keep orchestration in FastAPI's online query workflow. Next.js renders application
  stream events. Scheduled/indexing work stays in the worker; inference stays in
  configured HTTP services. This decision adds no Node agent service or model weights.
- Adapt the existing R09 typed tools and R11 answer checks to the runtime. Keep domain
  contracts/provider adapters independent of SDK event/message classes. Preserve R02's
  planner port and P12 summary behavior when refactoring shared HTTP code.
- Configure URL, model, credentials, protocol, timeouts and retries through existing
  `LLM_*` settings. OpenAI-compatible local/provider endpoints remain supported; use
  an explicit compatible model adapter, such as `OpenAIChatCompletionsModel`, rather
  than accidentally falling back to OpenAI's default endpoint/model. The SDK choice
  does not require an OpenAI-hosted model. Verify streaming/tool support per endpoint.
- Disable SDK trace export before creating/running agents for local/restricted data,
  using the SDK's tracing-disable configuration. Local R13 audit remains required.
  SDK usage must not send questions, captions, frames, tool results or traces to an
  unapproved service. Do not require an unrelated OpenAI cloud key for a local model.
- Preserve per-question state isolation and stateless JWT authentication. This choice
  does not introduce SDK sessions, persistent model conversations or multiple agents.
- Retain `QUERY_MAX_TOOL_CALLS` and `QUERY_DEADLINE_SECONDS`; initially six tool calls
  and a 60-second query budget. Count each invocation, including refused calls. SDK
  turn limits are separate from tool-call limits. Bound both and avoid multiplied
  SDK/client retries; give tools the remaining deadline and stop admitting new work
  on exhaustion. Start with sequential tool execution.
- Pin compatible dependencies and regenerate affected locks when implementing; use
  the feature branch workflow and full local gate. This documentation change installs
  no SDK, changes no dependency lock and activates no query route.

Official references checked for this decision: [SDK models and compatible providers](https://openai.github.io/openai-agents-python/models/),
[streaming and runner lifecycle](https://openai.github.io/openai-agents-python/streaming/),
[tracing configuration](https://openai.github.io/openai-agents-python/tracing/).
Implementation must verify APIs against its selected, pinned SDK release.

## Chat experience

After submission, show the user's question immediately and maintain one assistant
turn that updates as the request runs:

1. Show a working indicator with concise server-backed status, such as “Understanding
   your question” or “Preparing the answer”. A “Thinking…” indicator means work is in
   progress; it must not display private model reasoning or invented thought steps.
2. Show tool activity as compact bubbles/cards in the turn. Use public, server-defined
   labels: “Searching recordings”, “Checking events”, “Reading summaries”, “Locating
   the moment” and “Inspecting a clip”. Track running/completed/failed/cancelled states.
   Completed means the call completed, not that matching evidence was found. Show a
   safe empty-result label separately. Keep raw arguments, SQL, storage paths, model
   reasoning and unfiltered tool results on the server.
3. Append answer text progressively during generation, as checked segments become
   available. Do not wait for the complete answer and then simulate streaming with a
   typewriter animation. Keep activity and already accepted text visible while the
   next tool or generation step is running; mark the turn as unfinished until final.
4. Preserve clickable citations, evidence cards, player jumps, timeline and multilingual
   layout. Reuse shared Tailwind/shadcn components, forest/sage tokens and top-right
   notifications. Use accessible state labels, restrained animation/reduced-motion
   support and responsive layout. Avoid announcing every text token to screen readers.
5. Provide Stop and useful interruption/error/retry states. Cancellation must propagate
   to the SDK run and request-owned tasks; drain/close resources and prevent subsequent
   tool/model calls. Aborting the browser stream alone is insufficient. Remote inference
   cancellation is provider-dependent; do not claim a remote GPU task was killed.

## Stream text while preserving evidence checks

R11's citation, access, sensitive-attribute, SQL-count and abstention checks remain
mandatory. Do not directly relay all provider deltas to the browser. Buffer only a
small meaningful segment (for example, a complete sentence plus its citations), check
it against the current authorized evidence, then emit its accepted text while the
remaining answer is still being generated. Non-factual status messages can stream
immediately. The initial segment check must happen before the segment is visible.

Run the full R11 final validation as well. Correction, publication/access revocation or
failure can invalidate earlier segments: the stream must support resetting/replacing
the visible answer and removing invalid citations/evidence. Replace with the checked
answer, abstention or evidence-only/error outcome; never leave unsupported text looking
like a completed answer. An interrupted partial answer stays visibly incomplete.

The existing R12 rule “draft text is never streamed” describes the old implementation.
The new target is incremental **checked** text, preserving the specification's evidence
requirements. Delaying the entire answer until final is not the streaming acceptance
target. Providers without required streaming support must be reported as unsupported
or as an explicit degraded mode, not passed off as completed streaming integration.

## Application stream contract and implementation handoff

The current transport is `POST /api/queries` returning NDJSON. Extend/version the
application protocol together with its frontend consumer; do not expose the SDK's raw
event objects. This decision does not require changing to SSE or WebSocket or remove
the specification's separate WebSocket requirements. No transport change is made here.

Before integration, Ons and Boutheina should agree versioned schemas/fixtures for:

| Event purpose | Required behavior |
| --- | --- |
| Progress | Actual workflow phase with a safe public label |
| Tool start/update/end | Correlated call identifier, public tool label, lifecycle state; no raw arguments/results |
| Answer text delta | Append only accepted text to the correct query/message/version, with valid citation references |
| Answer reset/replacement | Supersede earlier text/evidence atomically on correction or revocation |
| Terminal outcome | Exactly one final checked answer, rejection, cancellation or error; final evidence agrees with visible text |

These are event responsibilities, not frozen event names or an already approved schema.
Use stable query/message/call IDs, sequence/version handling and bounded buffers so
late, duplicate or cancelled-run events cannot corrupt a later question. Extend R01
using its existing coordination rules; leave P01 processing contracts unchanged.

Map SDK text and tool lifecycle events into this protocol server-side. Preserve proxy
flush/no-buffering behavior. R13 history/audit should persist the agreed checked outcome
and tool states; do not persist a partial draft as a successful answer. Coordinate with
R13's current branch before editing shared query routes or migrations.

## Readiness and acceptance

Ons can start the R08 migration, stream contract design and R12 UI with explicitly
labelled fixtures/mocked provider streams. Live search still needs Boutheina's real
R03-R05 adapters, Ali's P08/P09 outputs, Gheith Mahmoud's P10/P13/P14 indexes/validation,
Mohamed Elgheith's P15 publication and a configured compatible text LLM. None of those
handoffs is supplied by choosing an SDK. Keep unavailable routes truthful.

Before marking this extension implemented, verify:

- The SDK calls an allowed configured endpoint, with no implicit provider/trace export;
  existing tool authorization, question scope, budget, error and evidence tests pass.
- A deterministic streaming test shows a first checked segment reaching the client
  before model completion; it is not merely chunking a completed answer afterwards.
- Tool bubbles update correctly across multiple calls, no-match results and failures;
  reset/correction/revocation removes invalid content and references.
- Stop/disconnect/timeout cleans up request-owned work, prevents later calls and marks
  partial text incomplete. Exercise split NDJSON chunks, Unicode/Arabic, duplicate/late
  events, client retries and available/unavailable states through frontend and backend.
- The full local validation pipeline passes. Keep real-provider compatibility and model
  quality checks separate from fixtures. Update R08/R09/R11/R12/R13 status only for
  actually completed work, with evidence and remaining handoffs.

## Implementation status

19 December 2026, Ons. Branch `feat/r08-agents-sdk-streaming`.

| Check from the list above | Result |
| --- | --- |
| Allowed endpoint, no trace export | `answer_model` uses only `LLM_*` settings; tracing is off. [Test](../tests/test_answer_streaming.py) |
| First checked segment before the model finishes | Passed: the scripted model is held back after the first sentence, and that sentence has already reached the client |
| Tool cards: several calls, no match, failure | Passed; no argument or error text is sent |
| Reset and correction | Passed: a wrong sentence is never sent; a correction or a tool call sends `reset` |
| Stop, disconnect, timeout | Passed: no later tool or model call; leaving the page cancels the run and saves `CANCELLED`; the deadline stops the run |
| Split lines, Arabic, repeated or late lines | Client ignores another `query_id`, a `seq` already seen and anything after the final line; reads split lines. Arabic sentences stream one by one (test). Browser check with a word-by-word scripted model |
| Full local pipeline | PostgreSQL suite and migrations passed (761 passed). `scripts/check.py` not run: Docker is not running on this PC |

Stream events 1.0 were agreed with Boutheina on 19 Dec 2026 ([R01](Query_Contracts.md#stream-events-10)).
Still needed: a real model server that streams tool calls; and the live index and search from the
teammates named above.
