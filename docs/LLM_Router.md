# R08 LLM router (partial)

Owner: Ons (R08). Code: [`inference/llm_router.py`](../shared/src/recallcam_shared/inference/llm_router.py).
One routing policy serves text and vision requests:

| Path | Used by | Code |
| --- | --- | --- |
| HTTP client | R02 planner, P12 summaries, evaluation CLI | [`inference/llm.py`](../shared/src/recallcam_shared/inference/llm.py) `HttpLLMClient` |
| OpenAI Agents SDK model | R08 answering agent | [`query/answer_model.py`](../backend/src/recallcam_backend/query/answer_model.py) `RoutedChatModel` |

## Shared vision routing

P11 captions, camera scene drafts, R10 inspection and manual model probes use the
[vision adapter](../shared/src/recallcam_shared/inference/vlm.py) or the same routing
policy. Vision uses the existing LLM credentials. Configure only routes approved for
footage at the selected endpoint. Keep the scene and inspection approvals in place.

With `LLM_ROUTER_ENABLED=true`, only routes matching both `VLM_BASE_URL` and
`VLM_MODEL_ID` qualify. No match fails before sending images. With routing off,
`LLM_API_KEYS` uses the same matching rule. In single-key mode, `LLM_API_KEY` is
sent only to the same API base. A separate unauthenticated vision server receives no key.

A 429 blocks the project's other keys for both text and vision via Redis. Keep keys
from the same quota project under the same project name. Switching is bounded by
`LLM_ROUTER_MAX_SWITCHES` and the request deadline. VLM transient retries use
`VLM_MAX_RETRIES`. Shared capacity can still be exhausted. No priority is reserved
for either workload.

## Several keys on one endpoint (`LLM_API_KEYS`)

Requested by Mohamed Elgheith; written by Gheith Mahmoud on top of this router. With the
router **off**, `LLM_API_KEYS` lists keys for the single `LLM_BASE_URL` / `LLM_MODEL_ID`,
comma-separated, in the order to try them (`key #1`, `key #2`…). Blanks and repeats are
dropped. Empty: `LLM_API_KEY` is used exactly as before. With the router on,
`LLM_ROUTE_<n>_*` win and `LLM_API_KEYS` is ignored.

| Failure | Action with `LLM_API_KEYS` |
| --- | --- |
| 429 | That key cools down for `Retry-After` (or `RetryInfo`), else `LLM_ROUTER_COOLDOWN_SECONDS`; a `PerDay` quota until the quota midnight. The call moves to the next key |
| 401, 403, or a 400 that explicitly reports an invalid key (`API_KEY_INVALID`, `invalid_api_key`, "API key not valid") | The key is **disabled until the process restarts** and the call moves to the next key |
| Other 400 | Returned at once (`REJECTED`); no other key is tried |
| Timeout, connection, 408, 5xx | Same key again with backoff (0.5 s, 1 s…, at most 8 s), up to `LLM_MAX_RETRIES`, then the error. Another key cannot fix a provider outage |
| No key left | `LLMError` with "No LLM API key is available: every configured key is rate-limited or was refused" (`RATE_LIMITED`, or `AUTHENTICATION` when the last key was refused). With every key cooling or disabled, no request is sent |

- **Each key at most once per call:** a call never returns to a key it already tried for a
  key failure, so it ends after at most one attempt per key (plus same-key retries for
  transient errors). `LLM_ROUTER_MAX_SWITCHES` does not apply here.
- **Shared state:** with two keys or more, cooldowns are shared through Redis like the
  router's (one entry per key position, no credential). Disabled keys are kept per process,
  as a SHA-256 digest in memory only: each backend process and the worker learn it on their
  own first refusal, and a restart clears it.
- **Quotas:** Gemini counts limits per Google project, not per key. Two keys of one project
  give no extra capacity: give each member's key its own project, or use
  `LLM_ROUTE_<n>_PROJECT` to say which keys share one.
- **Approval:** as for routes, keys that reach an external provider need
  `LLM_EXTERNAL_PROVIDER_APPROVED=true`. The single `LLM_API_KEY` path is unchanged.
- **Secrets:** real keys go only in the git-ignored root `.env`; `.env.example` holds an
  empty `LLM_API_KEYS=`. Logs and errors name `key #n`, never a key. Recreate the backend
  and worker after editing `.env`.
- The explicit invalid-key 400 is also a refused credential for `LLM_ROUTE_<n>_*` routes
  (skipped for that call, as for 401/403); every other 400 is still final there.

Tests: [`tests/test_llm_api_keys.py`](../tests/test_llm_api_keys.py) runs the real HTTP
client against a local mocked server with fake keys: 429 failover with `Retry-After` and
the default cooldown, cooldown expiry, refused keys (401, 403, invalid-key 400) disabled
until restart, other 400s, same-key retries for 5xx and timeouts, every key exhausted,
single-key compatibility, router precedence, approval, and no key in logs, errors or reprs.

## Routes and projects

A route is one authorized credential on one OpenAI-compatible endpoint: `LLM_ROUTE_<n>_*`,
up to five. Each route names the **quota project** it bills. Google applies Gemini API rate
limits per project, not per API key ([rate limits](https://ai.google.dev/gemini-api/docs/rate-limits)),
so a rate limit blocks the whole project: two keys of one project are never two capacities.
Use only credentials the team is authorized to use, and keep each project's own limits.
The router is for failover, not for adding free quota.

| Variable | Meaning |
| --- | --- |
| `LLM_ROUTER_ENABLED` | Turns the router on |
| `LLM_EXTERNAL_PROVIDER_APPROVED` | Required when a route leaves the deployment (any host that is not loopback, private or `host.docker.internal`). Questions, captions and summaries would then reach that provider. Set it only after the team approved the provider for this data ([AGENTS.md](../AGENTS.md)) |
| `LLM_ROUTE_<n>_PROJECT` | The quota project of the key; required with the key |
| `LLM_ROUTE_<n>_API_KEY` | The key. Server-side only |
| `LLM_ROUTE_<n>_BASE_URL` | Default `LLM_BASE_URL`; no provider URL is hardcoded |
| `LLM_ROUTE_<n>_MODEL_ID` | Default `LLM_MODEL_ID` |
| `LLM_ROUTER_MAX_SWITCHES` | Moves to another route within one call. Default 2 |
| `LLM_ROUTER_COOLDOWN_SECONDS` | Cooldown after a 429 that gives no delay. Default 60 |
| `LLM_QUOTA_TIMEZONE` | Daily quota reset timezone, configured in `.env`; code defaults to UTC |
| `LLM_MAX_RETRIES`, `LLM_TIMEOUT_SECONDS` | Unchanged: retries of one route, and the budget of one call |

Gemini's free tier lets Google's reviewers read inputs and asks not to send personal data
([terms](https://ai.google.dev/gemini-api/terms)). Surveillance questions and captions are
personal data: approval should name a paid project or an equivalent agreement.

## What happens on a failure

| Failure | Action |
| --- | --- |
| 429, per-minute limit | The project cools down for `Retry-After`, else the `google.rpc.RetryInfo` delay, else `LLM_ROUTER_COOLDOWN_SECONDS`. The call moves to the next route of **another** project. With no other project, it waits once if the cooldown ends within its budget |
| 429 with a `PerDay` quota ID | Daily quota spent: the project cools down until midnight in the configured `LLM_QUOTA_TIMEZONE`. Never retried; the short `RetryInfo` delay is ignored |
| 401, 403 | This key is skipped for the call, without cooling the project; another key may work |
| 408, 5xx, timeout, connection | Same route again with backoff (0.5 s, 1 s…, at most 8 s), up to `LLM_MAX_RETRIES`, then another route |
| Other 4xx | The request is wrong: no retry anywhere |
| Nothing eligible | `LLMError(RATE_LIMITED)` at once, with no request sent. The agent reports `LLM_UNAVAILABLE` |

A call never waits past its own budget and never moves more than `LLM_ROUTER_MAX_SWITCHES`
times. The budget (`LLM_TIMEOUT_SECONDS`) bounds the whole call: in the SDK path each
attempt, each wait and each streamed event gets only the time left, then the call ends
with `LLMError(TIMEOUT)` and the provider stream is closed. The OpenAI client in the SDK path has `max_retries=0` and the runner's opt-in
`ModelSettings.retry` stays off, so only the router retries.

## Streaming, tools and cancellation

- A model call is one turn. The SDK runs the tools between turns and sends their results
  with the next turn, so moving to another route never repeats a tool: the new route
  continues with the results.
- A stream moves to another route only **before its first event**. The SDK sends the
  request before it yields anything, so no text was shown. Once an event arrived, a
  failure ends the turn: the agent returns `EVIDENCE_ONLY` or `FAILED` with
  `LLM_UNAVAILABLE`, and the final stream line replaces any text shown.
- Cancellation (Stop, a closed page, the question deadline) is never retried.
- `Answer.model` names the model of the route that answered.

## Shared cooldowns

With the router on, cooldowns are shared through Redis (`REDIS_URL`) by every backend
process and the worker. A key `recallcam:llm:cooldown:<hash>` holds the hash of the project
name, the end time and the kind, with a TTL; no credential and no project name. A later end
always wins: one Lua script compares and writes in a single Redis step, so two processes
blocking at once never replace a longer cooldown, or its TTL, with a shorter one. If Redis is unreachable, each process keeps its own cooldowns and logs one
warning. Nothing runs in the background: entries expire by themselves.

Errors and logs name the route (`route-2`), never the key, the project or the provider's
error body. Job snapshots are unchanged and hold no router setting.

## Status

- 20 December 2026 · [`tests/test_llm_router.py`](../tests/test_llm_router.py) (36 tests)
  with mocked provider responses and scripted SDK models: success, project-scoped cooldowns,
  per-minute and daily 429s, `Retry-After` and `RetryInfo`, exhausted routes, bounded
  switches, refused keys, timeouts, concurrent calls, Redis sharing and fallback,
  streaming failures before and after the first event, tool continuity and cancellation.
  No request reached Google and no real key was used.
- 20 December 2026 · `python scripts/check.py` passed on this branch merged with main
  (lint, formatting, integration, PostgreSQL/Redis suite, frontend build).
- 21 December 2026 · one real request through `RoutedChatModel.stream_response` to
  Gemini's OpenAI-compatible endpoint (`gemini-3.5-flash-lite`, free tier, one route), after
  the team chose Gemini with one key per member. One invented question, one tool offered, no
  footage, caption or camera data. The request with `parallel_tool_calls=false` was accepted,
  the first event arrived after 5.4-5.8 s and the stream returned one `query_events` call
  with valid arguments. A first try with `gemini-2.5-flash` returned HTTP 404 (the model is no
  longer listed for this key) and the router reported it as a sanitized error.
- 22 December 2026 · live checks on Gemini (`gemini-3.5-flash-lite`, free tier, router off,
  one key), invented questions and the repository's test fixture only, no footage:
  - **Planner, `response_format`:** three questions (French, English, Arabic) each gave a
    valid `QueryPlan` from the JSON schema: right language, camera, aggregation (count for
    the "how many" question) and time range (3.7-18.5 s).
  - **Full agent run:** the agent called `search_chunks` once, read the result and answered
    in French with one citation: `ANSWERED`, "Une personne avec un sac à dos rouge est
    entrée à 10:00 [c1]." (42.5 s). Its first draft named the camera by its identifier; the
    check refused it and the corrected answer was clean.
  - **Finding:** when the question already carried clip `c1` without a caption and the tool
    returned the same `c1` with a matching caption, the model replied `NOT_FOUND` (3 of 3
    runs). Without the uncaptioned copy it answered. A clip met first without a caption can
    therefore hide its later caption from this model; to check on real indexes. Addressed
    the same day in R11 by one reread before abstaining (2 of 3 runs then answered; an
    unrelated caption still gave `NOT_FOUND`): see [Grounded answers](Grounded_Answers.md).
  - **Real 429:** a burst of 20 tiny requests gave 15 × 200, 1 × 503 and 4 × 429. The free
    tier allows 15 requests per minute per project and model. The 429 body is wrapped in a
    list, has no `Retry-After` header, and carries `QuotaFailure`
    (`GenerateRequestsPerMinutePerProjectPerModel-FreeTier`) and `RetryInfo` (`59s`).
    `failure_of_status` read it as a per-minute `rate_limit` with a 59 s cooldown and
    `RATE_LIMITED`, as the mocked tests expected.
- 23-24 December 2026 · the agent answered questions on a real published index with live
  tools (development footage, router off, one key): see the
  [development pilot](Answer_Evaluation.md#development-pilot).
- 24 December 2026 · **real daily 429** from Gemini, met during replays with one key: 500
  requests a day on the free tier, for each project and model. The body is a list with
  `QuotaFailure` (`GenerateRequestsPerDayPerProjectPerModel-FreeTier`) and `RetryInfo`
  (`53231s`), without a `Retry-After` header. `failure_of_status` read it as `daily_quota`,
  and `next_quota_day` with `LLM_QUOTA_TIMEZONE=America/Los_Angeles` gave the same moment as
  Gemini: 09:00 in Tunis the next day. The move to another key was not tried: only one key
  was configured.
- Not verified: `QUERY_REASONING_EFFORT` on a provider other than Gemini (a route that
  refuses the field needs it blank).
- Historical limitation: the former readiness check only inspected `LLM_BASE_URL`. The new [manual model-health feature](Manual_Model_Health.md) is router-aware and event-driven; its verification remains pending.

## Deployment review — 21 December 2026

Mohamed Elgheith reviewed R08 at main `529a16e`. The Python router is implemented;
full deployment readiness remains pending the findings below, owned by Ons (R08).

The P04 Compose wiring now passes the router flags and all five route definitions to
the backend and worker through their shared Python environment. Previously none of the
new router variables were forwarded, so editing root `.env` alone could not enable it.
A Compose configuration check with five fake keys confirmed both services receive every
route and the frontend receives no LLM credentials. Recreate backend/worker after changes.
To allow one call to reach all five configured routes, use
`LLM_ROUTER_MAX_SWITCHES=4`; the default two permits at most three route attempts.

Two additional fixture probes reproduced unresolved issues:

- `RedisCooldowns.block` reads and then writes in separate Redis operations. Interleaved
  writers can replace a longer cooldown with a shorter one. A new process then sees the
  shorter end time. Ons needs an atomic update that preserves the latest end and TTL,
  with a concurrent-write regression check.
- `RoutedChatModel` gives each underlying SDK client the full timeout and does not bound
  calls/streams with the remaining `Attempts` budget. A scripted model delayed 80 ms
  returned successfully with a 20 ms router budget. Ons needs a remaining-time deadline
  across attempts, sleeps and streaming, with timeout/cancellation regression checks.
  The answering agent's outer question deadline exists separately; it does not enforce
  the router's advertised per-call budget.

These probes used in-memory Redis and scripted models; no provider requests or real
credentials. Existing provider limitations above remain: real 429 responses, structured
JSON output and a complete tool/results/checked-answer run still need verification.
Keep routing disabled in an unconfigured local environment. Populate each `_PROJECT`
with the actual quota-project identifier paired with its key; leave unused pairs blank.
The full local gate passed on 21 December 2026: 1,263 tests passed, three skipped,
plus container integration, schema checks and frontend typecheck/production build.
The two additional probes above remain findings outside the existing passing suite.

### Fixes — 22 December 2026 (Ons)

- **Redis cooldowns.** `RedisCooldowns.block` now runs one Lua script (`LATER_END_WINS`):
  it keeps the stored entry and its TTL when it already ends at least as late, otherwise
  writes the new one with its TTL. No read-then-write remains in Python. Tests: the block is
  one operation, and `test_real_redis_concurrent_blocks_keep_the_latest_end_and_its_ttl`
  makes 16 threads block one project at once, five times, on the disposable Redis that
  `scripts/check.py` provides (`RECALLCAM_TEST_REDIS_URL`; skipped without it).
- **SDK deadline.** `RoutedChatModel` runs each `get_response` and each `anext` of a
  stream under `asyncio.timeout(remaining)`, taken from the call's `Attempts`. When it runs
  out, the call raises `LLMError(TIMEOUT)` without retrying and closes the provider stream.
  Tests on the real clock: the 80 ms / 20 ms probe now ends with `TIMEOUT`; a stream that
  stalls before or after its first events ends at the budget and is closed; a route that
  fails after 30 ms leaves only the rest of a 60 ms budget to the next route; a cancelled
  stream closes the provider stream. On the previous code, four of these tests fail.
- `tests/test_llm_router.py`: 42 passed, 1 skipped (the real-Redis test, Docker off).
  Answer agent, streaming, grounded answers and investigation tests pass. Not yet run:
  the real-Redis test and the full `scripts/check.py`.

## Normal application connection

[Investigation runtime](Investigation_Runtime.md) now composes the planner, answering
agent and scoped tools with this router. It does not require a published index to accept
a question. This new integration is untested at the user’s request; no Gemini request or
full local gate has been run for it. The two deployment-review findings above are fixed
on 22 December 2026 (see Fixes above); real 429 responses and a full agent run with
Gemini remain to be verified.
