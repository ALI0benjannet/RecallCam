# Normal Investigate runtime — R08/R09/R12 integration

Implemented by Mohamed Elgheith on `feat/investigate-runtime`, from main `a7a3784`.
Ons retains ownership of R08/R09/R11/R12/R13 and Boutheina of planning/retrieval.
This is application composition requested by the team lead, not a new agent framework,
development switch, fixture archive or replacement for the specification.

## User-visible behavior

With a configured text LLM, Investigate accepts questions even if there are no cameras,
no recordings or no published index. Missing indexed coverage reaches the LLM through
the same typed tools as a populated archive. All nine schemas are always offered:
`search_chunks`, `query_events`, `find_sequence`, `search_tracks`, `count_chosen_tracks`,
`get_track`, `get_summary`, `ground_moment`, `inspect_clip` ([R09 tools](Agent_Tools.md)).
Schemas are function interfaces, not unrestricted database access or arbitrary SQL.

The normal sequence is:

```text
Authenticated Investigate form + required purpose
→ streamed question endpoint + durable question record
→ LLM query planner (real configured router)
→ authorized catalogue / first-pass retrieval where possible
→ OpenAI Agents SDK with all nine scoped tools
→ tool execution → result back to LLM → more tools or final answer
→ citation/number/language checks → streamed checked text + final outcome
→ question history, tool audit, feedback and evidence UI
```

The model chooses tool arguments within the user's authorized cameras, period and
original question. Limits, sensitive-query filtering, Stop, audit, evidence checks,
private storage and deletion checks remain in force. Only published, source-matching
revisions are searchable; admitting a question never admits unfinished indexing output.

## Empty data is different from a negative search

R04 `build_scope` still refuses unpublished data. The workflow catches **only** its
`INDEX_UNAVAILABLE` result and lets the answering agent call tools. It does not catch
inactive-account or unauthorized-camera errors as an empty archive. The planner permits
an empty available-camera list, while still rejecting invented/inaccessible camera IDs.

Before execution each tool checks fresh authorized scope. If no published revision exists,
its response contains `result.availability = "no_index"`, an explanation and no evidence
or count. The model returns the internal `NOT_FOUND` abstention marker, after which the
application renders the localized explanation that no indexed recording data is available
and that this says nothing about whether an event happened. No footage claims are allowed.

This uses the existing Answer 1.0 `NOT_FOUND` outcome with **count=null**. The text
explicitly describes missing coverage. A successful search with no matching evidence
keeps the existing no-match explanation. A real SQL zero count remains a separate fact.
No public answer/stream contract fields or schema versions change.

A no-index lookup is audited as failed/unavailable, not a successful zero-result search;
its existing tool card ends in `failed`, without a `found` number. Its explanatory payload
still goes back to the model. If collections/encoders fail despite published metadata,
the failed retriever is reported as unavailable; other retrievers can continue. When none
of the relevant retrievers ran, the first pass is not labelled a successful empty search.
An unavailable service must never become proof that no event occurred.

The final no-index explanation is application-owned/localized and shown when the model
abstains. Unchecked model prose is never streamed as an answer. An invented citation,
count or unsupported sentence still triggers R11 correction or a degraded outcome.

## Composition and resource ownership

[`query/runtime.py`](../backend/src/recallcam_backend/query/runtime.py) is installed by
FastAPI lifespan after the database factory exists. It uses:

| Component | Connected adapter |
| --- | --- |
| Planner | `QueryPlanner(HttpLLMClient)` through the configured LLM router |
| Answer loop | `AnswerAgent` + `RoutedChatModel`, one SDK model per question |
| Catalogue/cameras | Fresh PostgreSQL catalogue and camera names/timezones |
| Counts/event search | `PostgresEventStore` → R03 event retriever → R05 ranker |
| Caption text | `PostgresCaptions`, P11 outputs scoped to revision and chunk IDs |
| Summary text | Existing `PostgresSummaries` reader |
| BM25 | Existing Qdrant lexical reader and tokenizer |
| Dense retrieval | Optional configured HTTP query encoders + existing Qdrant readers |
| Clip inspection | Existing private original resolver/frame loader and HTTP VLM inspector, bound to caller/plan |
| Temporal grounding | Configured HTTP port returning existing R01 `GroundedMoment` records |

No model weights are loaded in FastAPI. No index collection is created by a question.
Clients for planning, retrieval, embeddings, grounding and inspection close after their
question/call. The SDK model closes on its own execution event loop. The router policy
and cooldown store are shared for the API process and closed at lifespan shutdown.
There is no new background job, scheduler or daemon in the backend.

`GET /api/queries/status` reports configuration readiness, not index population or a
successful provider probe. An unavailable workflow/configuration gives HTTP 503 on POST.
No-index questions do not return 501. Provider authentication/rejection/invalid-JSON
errors are sanitized before the UI sees them. [Manual model health](Manual_Model_Health.md) now observes real router requests and
explicit tiny checks; it no longer probes a separate native LLM endpoint automatically.

## Configuration

All variables are in `.env.example` and Compose's shared Python environment. Credentials
are backend/worker-only and never passed to the frontend. Recreate services after editing
`.env`; restart alone does not reload environment settings.

- Existing `LLM_*`, router routes and approved-provider settings configure planning and
  answering. At least one key/project/model route is needed with the router enabled.
  Same-key duplicates must use the same quota-project label. See [LLM Router](LLM_Router.md).
- `QUERY_TIMEZONE` defaults to UTC when selected cameras do not define a single timezone.
- `QUERY_SERVICE_TIMEOUT_SECONDS` defaults to 15 seconds per query-service HTTP request.
- `QUERY_ENCODER_WARMUP_TIMEOUT_SECONDS` defaults to 120 seconds: the first dense
  retrieval of a question waits for a cold query encoder service to load its model
  instead of skipping dense retrievers. Only HTTP 429 and read timeouts are retried;
  set 0 to disable the wait. See [query encoder services](Query_Embedding_Services.md#startup-and-caches).
- Optional text encoding: `QUERY_TEXT_EMBEDDING_BASE_URL`, `_API_KEY`, `_MODEL_ID`,
  `_SPACE`, `_DIMENSIONS`, `_PREFIX`, plus `QUERY_CAPTION_COLLECTION` and
  `QUERY_SUMMARY_COLLECTION`. The prefix defaults to `"query: "` for E5.
- Optional visual-text encoding: `QUERY_VISUAL_EMBEDDING_BASE_URL`, `_API_KEY`,
  `_MODEL_ID`, `_SPACE`, `_DIMENSIONS`, plus `QUERY_VISUAL_COLLECTION`.
- Optional grounding: `QUERY_GROUNDING_BASE_URL`, `QUERY_GROUNDING_API_KEY`.

Blank optional service settings leave their schemas visible. A call requiring an absent
service says it is not configured. Other available retrievers can still answer. Dense
spaces and collection names must exactly match the published P10/P13 encoder versions;
never point the encoder at an unrelated model to make configuration appear complete.
Dimensions default to 768 as a configurable example, not a new model decision.

Embedding endpoints expose `POST <base>/embeddings` with OpenAI-compatible
`{model, input: [text...]}` and `{data: [{index, embedding: [number...]}]}`. Responses must
have the expected number/order/dimensions, finite nonzero vectors and matching Qdrant
embedding-space metadata. Query vectors are normalized before retrieval. A serving
adapter must reproduce indexing preprocessing; avoid adding the E5 prefix twice.

Grounding endpoints implement the normalized application port:

```json
{
  "query": "the action to locate",
  "candidate": "a full R01 RankedCandidate object",
  "window": "a full TimeRange object"
}
```

`POST <base>/ground` returns `{"moments": [...]}` with at most 20 R01 `GroundedMoment`
objects. Candidate/video/revision/camera/chunk identity, window bounds and relative-to-
absolute clock agreement are validated. R09 rechecks publication/access afterwards.
The [R06 service implementation](Temporal_Grounding_Service.md) extends this private
HTTP envelope with ordered `{reference, png}` samples prepared by the authorized
backend. R01 candidate/window/moment schemas remain unchanged. R07-only endpoints
may keep the original envelope; deployment/verification limits are recorded in the guide.

## Remaining real-service handoffs

- P15 publication/processing integration (Mohamed Elgheith) has a real completed
  recording receipt in [team testing](Team_Testing.md). Broader archive/recovery
  acceptance remains; normal questions still work with an empty archive.
- Query encoder HTTP serving is implemented by the [query embedding services](Query_Embedding_Services.md),
  coordinated by Mohamed Elgheith using Gheith Mahmoud’s P10/P13 encoders. Matching
  collection/space/version settings are supplied in `.env.example`; acceptance is recorded
  in the service guide. R06 now has separate [private-frame HTTP hosting](Temporal_Grounding_Service.md);
  real recording/chat grounding acceptance remains pending.
- R07 serving (Boutheina; hosting coordinated by Mohamed Elgheith) must implement the
  normalized grounding port, or an adapter around the existing trained grounder,
  before trained temporal grounding is available. R06 baseline serving is independent.
- R08 router cooldown/deadline findings remain with Ons as recorded in
  [the deployment review](LLM_Router.md#deployment-review--21-december-2026). The answering
  agent has its existing outer deadline. These findings are not an empty-index gate.

No fixtures or placeholder handlers are substituted for those handoffs.

## Manual verification requested by Mohamed Elgheith

Mohamed Elgheith reported a successful manual test and explicitly authorized merging
the runtime on 21 December 2026. The exact scenarios and provider traces were not
provided, so this is user-reported application verification, not an independent
measurement of retrieval accuracy or every integration. At the user's explicit request,
the agent did not run tests, the local validation pipeline, provider calls, browser checks
or a stack rebuild/start for this change. Only source edits and formatting were performed. Existing regression expectations were
updated for empty-camera planning, all tool schemas, explicit no-index outcomes and
HTTP 503 configuration failures; those tests were not executed.
The user-approved runtime can be merged; the automated gate remains unrun for this change.

From the repository root:

```sh
docker compose up -d --build
```

Log in, open **Investigate**, enter a question and its required purpose, then submit.
Suggested first case: "Find a person wearing a red jacket". With an empty archive,
expect planning/writing progress, at least one appropriate tool call, then the explicit
no-index explanation with no clips and no numerical zero. It is a real LLM request;
the separate Sample investigation button remains an invented UI sample.

Then check: a registered camera with an unprocessed recording still gives no-index;
a scoped published archive uses real readers; an unknown camera remains rejected;
protected-attribute requests remain refused; Stop prevents later model/tool calls;
provider failures display an error; and question history retains the outcome/tool audit.
Dense search, inspection and grounding need their configured services and actual evidence.

The next code verification gate remains `python scripts/check.py`, plus a real request
showing tool execution, its result returned to Gemini and a final streamed outcome.
Record any further detailed results in [Feature status](Feature_Status.md).
