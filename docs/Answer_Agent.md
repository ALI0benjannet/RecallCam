# R08 answering agent on the OpenAI Agents SDK (partial)

Owner: Ons (R08). Inputs: [R02 plan](Query_Planning.md) and [R05 ranked results](Fusion_Ranking.md). Output: the [`Answer`](../shared/src/recallcam_shared/contracts/answer.py) contract, version 1.0 ([R01](Query_Contracts.md)).

## Runtime

19 December 2026: R08 runs on the **OpenAI Agents SDK for Python** (`openai-agents==0.28.0`),
as agreed in [Agent runtime and streaming](Agent_Runtime_and_Streaming.md). The SDK
runs the model and the tool calls (`Runner.run_streamed`); RecallCam keeps the tools
(R09), the checks (R11), the limits and the final `Answer`.

- **Model:** [`answer_model(settings)`](../backend/src/recallcam_backend/query/answer_model.py)
  builds an `OpenAIChatCompletionsModel` on `LLM_BASE_URL` and `LLM_MODEL_ID`, with the
  `LLM_*` timeout, retries and output limit. It refuses an empty model ID and
  `LLM_API_STYLE=lmstudio-native`. It never falls back to OpenAI's own endpoint or needs
  an OpenAI key.
- **Privacy:** SDK tracing is disabled before any agent is created
  (`set_tracing_disabled(True)` and `RunConfig(tracing_disabled=True)`). Questions,
  captions and tool results stay on the server; R13 keeps the local audit.
- **Limits:** temperature 0, one tool at a time, `QUERY_MAX_TOOL_CALLS` tool calls (the
  SDK stops offering tools after that), and the `QUERY_DEADLINE_SECONDS` deadline for the
  agent's work. Its last quarter is kept for writing the answer: tools share the time
  before it, then they are withdrawn. No SDK sessions or memory: each question starts empty.
- **Several calls in one turn:** Gemini sends whole tool calls without an `index` and with
  one shared `id`, even with `parallel_tool_calls=False`. `ChatModel` gives each its own
  index and id; the SDK alone joined their arguments into one unreadable call. The calls
  still run one at a time.
- **Stop:** a cancel flag stops the SDK run; no tool or model call starts after it.
- **Streaming:** text is shown sentence by sentence once R11 accepts it. See
  [Investigation chat](Investigation_Chat.md#stream).
- The planner (R02) and P12 summaries still use `HttpLLMClient`; only R08 moved.
- **Routing:** both paths use the [LLM router](LLM_Router.md). The SDK model is a
  `RoutedChatModel`; its OpenAI clients do no retries of their own. Off by default.

| Part | Code |
| --- | --- |
| SDK model for the answer | [`query/answer_model.py`](../backend/src/recallcam_backend/query/answer_model.py) |
| Text-LLM HTTP client (planner, summaries) | [`inference/llm.py`](../shared/src/recallcam_shared/inference/llm.py) |
| Agent, SDK tools and checked segments | [`query/agent.py`](../backend/src/recallcam_backend/query/agent.py) |
| Stream events (1.0) | [`contracts/stream.py`](../shared/src/recallcam_shared/contracts/stream.py) |
| Port for the R09 tools | [`query/tools/base.py`](../backend/src/recallcam_backend/query/tools/base.py) |
| Prompt | [`answer_agent.v0.7`](../configs/prompts/answer_agent.v0.7.md) |

## LLM client

`HttpLLMClient` speaks the OpenAI-compatible chat protocol. `chat()` serves the agent and can serve P12 summaries. `complete_json()` is the `LLMClient` port that the R02 planner already expects. `LLM_API_STYLE=lmstudio-native` is refused for the text LLM, because only the OpenAI-compatible adapter exists; LM Studio also serves that protocol under `/v1`.

Every failure is an `LLMError` with a code. Connection errors, timeouts and HTTP 408/5xx are retried; a 429 cools down its quota project and may move the call to another route ([LLM router](LLM_Router.md)). Other statuses are not retried. Messages never contain prompts, response bodies or the API key. Callers of the planner must handle `LLMError`.

## Loop

1. The agent numbers the ranked clips `c1`, `c2`… and sends them with the question and plan. For a short period, the [lines, zones and tracks](Agent_Tools.md#tracks-lines-and-zones) come with them, listed apart. Without tools this is the specification's single-call baseline.
2. The model may call tools. Arguments are validated before anything runs. New clips receive the next ids; a known clip keeps its id.
3. Once the tool budget or the tools' share of the time is spent, tools are withdrawn and the model must answer from the clips it has.
4. The final text must pass the [R11 checks](Grounded_Answers.md#what-is-checked). An invalid text gets one correction turn; then only its supported part is kept, or nothing.

| Status | Meaning |
| --- | --- |
| `ANSWERED` | The text cites at least one retrieved clip |
| `NOT_FOUND` | A search succeeded and the evidence does not support an answer. Closest clips stay in `other_evidence` |
| `EVIDENCE_ONLY` | Generation failed; the retrieved clips are returned with a failure code |
| `FAILED` | Nothing can be concluded. A failed search never becomes `NOT_FOUND` |

## Settings

| Variable | Default | Limit |
| --- | --- | --- |
| `LLM_TIMEOUT_SECONDS` | 120 | One LLM call, retries included |
| `LLM_MAX_RETRIES` | 2 | Retries after a transient failure |
| `LLM_MAX_OUTPUT_TOKENS` | 2048 | Output of one call |
| `QUERY_MAX_TOOL_CALLS` | 6 | Tool calls per question, refused calls included |
| `QUERY_DEADLINE_SECONDS` | 60 | Agent's tools and answer (tools stop after 75 % of it). Planning and the first search come before and are not counted. Build limits with `AgentLimits.from_settings` |
| `QUERY_REASONING_EFFORT` | blank (`low` in `.env.example`) | Short reasoning before the answer: `minimal`, `low`, `medium` or `high`. Blank sends nothing, for providers that refuse the field. The planner and summaries are unchanged. Reasoning may count towards `LLM_MAX_OUTPUT_TOKENS` |

The deadline is checked between steps. A running tool is not interrupted, so each tool must respect the `timeout` it receives. Defaults are initial values, not measurements; the specification targets a median latency of 8 s or less.

## Answer contract 1.0 (agreed with Boutheina, R01)

Frozen on 18 December 2026 with the [query contracts](Query_Contracts.md). Two fields were added at the freeze:

- `EvidenceItem.candidate_id`: the R05 candidate a clip comes from. Ranked results and moments located inside a candidate keep it; a clip seen twice keeps the first known value. It stays empty for summaries and other clips found without R05.
- `Answer.count`: the SQL count of a counting (Q2) question. The agent takes the plan count from R05; without one, the `query_events` count that the text states. A count by line, zone or track is more exact: it is reported when the text states it and not the plan's own. An answered count with no SQL number behind it becomes `NOT_FOUND`. The count also stays in `ToolTrace`.

`RankedCandidate` carries no caption. The [R09 toolkit](Agent_Tools.md) adds it through `CaptionStore`, so R05 needs no change. Stream events for the [SDK migration](Agent_Runtime_and_Streaming.md) still need their own agreement.

## Status

- 19 December 2026 · Moved to the SDK. The [loop](../tests/test_answer_agent.py), [tool](../tests/test_agent_tools.py), [R11](../tests/test_grounded_answers.py) and [streaming](../tests/test_answer_streaming.py) tests pass through the real SDK runner with a scripted model ([`tests/chat_model.py`](../tests/chat_model.py)). Full suite with PostgreSQL: 761 passed, 33 skipped (Python 3.12, outside Docker).
- 17 December 2026 · [client](../tests/test_llm_client.py) and loop tests passed with mocked HTTP responses, a scripted LLM and a fixture tool.
- 23-24 December 2026 · first questions on a real published index with live tools, development footage only ([pilot](Answer_Evaluation.md#development-pilot)). Added after them: time kept for the answer, separate tool calls for Gemini ([test](../tests/test_answer_model.py)), the planned count used only when it answers the question, optional short reasoning and prompt v0.5. A tool that does not respect its `timeout` (the R05 search) is still not interrupted.
- 24 December 2026 · prompt v0.6 with tracks, lines and zones ([replays](Answer_Evaluation.md#replays-with-the-track-tools)). A tool result may now hold 20,000 characters: sixteen tracks with their captions.
- 24 December 2026 · prompt v0.7 adds one rule: events that follow each other are asked with [`find_sequence`](Agent_Tools.md#event-sequences). Tested with a scripted model only; the replays above used v0.6.
- Not checked yet: whether a given local server (for example LM Studio or vLLM) streams tool calls correctly through the SDK. The team uses Gemini.
- The [R09 tools](Agent_Tools.md) exist with fixture dependencies. The [application runtime](Investigation_Runtime.md) builds them for each question.
