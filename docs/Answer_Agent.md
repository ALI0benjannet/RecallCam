# R08 LLM client and bounded tool loop (partial)

Owner: Ons (R08). Inputs: [R02 plan](Query_Planning.md) and [R05 ranked results](Fusion_Ranking.md). Output: the draft [`Answer`](../shared/src/recallcam_shared/contracts/answer.py) contract.

## Agreed next implementation

18 December 2026: use the **OpenAI Agents SDK for Python** (`openai-agents`) for R08.
Follow [Agent runtime and streaming](Agent_Runtime_and_Streaming.md) for provider
configuration, bounded execution, trace privacy and progressive checked output.
Refactor the existing loop through the SDK while reusing R09 tools and R11 checks.
**Migration is pending.** The implementation and verification below describe the
current custom loop, not an SDK integration. Shared planner/P12 HTTP ports remain
supported as the runtime is adapted.

| Part | Code |
| --- | --- |
| Text-LLM HTTP client | [`inference/llm.py`](../shared/src/recallcam_shared/inference/llm.py) |
| Tool loop | [`query/agent.py`](../backend/src/recallcam_backend/query/agent.py) |
| Port for the R09 tools | [`query/tools/base.py`](../backend/src/recallcam_backend/query/tools/base.py) |
| Prompt | [`answer_agent.v0.2`](../configs/prompts/answer_agent.v0.2.md) |

## LLM client

`HttpLLMClient` speaks the OpenAI-compatible chat protocol. `chat()` serves the agent and can serve P12 summaries. `complete_json()` is the `LLMClient` port that the R02 planner already expects. `LLM_API_STYLE=lmstudio-native` is refused for the text LLM, because only the OpenAI-compatible adapter exists; LM Studio also serves that protocol under `/v1`.

Every failure is an `LLMError` with a code. Connection errors, timeouts and HTTP 408/429/5xx are retried. Other statuses are not. Messages never contain prompts, response bodies or the API key. Callers of the planner must handle `LLMError`.

## Loop

1. The agent numbers the ranked clips `c1`, `c2`… and sends them with the question and plan. Without tools this is the specification's single-call baseline.
2. The model may call tools. Arguments are validated before anything runs. New clips receive the next ids; a known clip keeps its id.
3. Once the tool budget is spent, tools are withdrawn and the model must answer.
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
| `QUERY_DEADLINE_SECONDS` | 60 | Whole question. Build limits with `AgentLimits.from_settings` |

The deadline is checked between steps. A running tool is not interrupted, so each tool must respect the `timeout` it receives. Defaults are initial values, not measurements; the specification targets a median latency of 8 s or less.

## To agree with Boutheina (R01)

- The `Answer` / `Citation` shape, then freeze it with the query contracts. 18 December 2026: Boutheina approved the shape and proposed two additions before moving `query.py` and `answer.py` from 0.1 to 1.0 in one change: an optional `candidate_id` in `EvidenceItem` (link to the R05 result, for the R13 audit) and a `count` field in `Answer` for Q2 questions. Ons agrees; the change is not made yet.
- The [stream events](Agent_Runtime_and_Streaming.md#application-stream-contract-and-implementation-handoff) (progress, tool cards, checked text, reset, final outcome) need their own versioned schemas, agreed in the same way.
- `RankedCandidate` carries no caption. The [R09 toolkit](Agent_Tools.md) now adds it through `CaptionStore`, so R05 needs no change.

## Status

- 17 December 2026 · [client](../tests/test_llm_client.py) and [loop](../tests/test_answer_agent.py) tests passed (51 tests, Python 3.12, outside Docker) with mocked HTTP responses, a scripted LLM and a fixture tool. Ruff and Black passed for the new files.
- No real model has been called. Answer quality, tool-calling ability and latency are unknown.
- The [R09 tools](Agent_Tools.md) exist with fixture dependencies. The [R12 route](Investigation_Chat.md) streams the progress of the loop, but returns HTTP 501 until an index is published.
