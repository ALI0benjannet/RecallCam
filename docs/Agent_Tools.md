# R09 agent tools (partial)

Owner: Ons (R09). Code: [`query/tools/toolkit.py`](../backend/src/recallcam_backend/query/tools/toolkit.py). Consumer: the [R08 loop](Answer_Agent.md). Create one `Toolkit` per question. A tool whose dependency is missing is not offered to the model.

Since 19 December 2026 each tool is given to the [OpenAI Agents SDK](Agent_Runtime_and_Streaming.md)
as a `FunctionTool` with the same JSON schema, scope checks and time limit. Tools run
one at a time. Each call sends a card to the chat: a public label (such as "Searching
recordings"), `running`, then `completed` with the number of clips found, `failed` or
`cancelled`. Arguments and results never leave the server. A tool name the model
invents is answered with an error and recorded as `UNKNOWN_TOOL`.

| Tool | What the model may ask | Needs |
| --- | --- | --- |
| `search_chunks` | Rewritten search text, narrower cameras or period | [R05 ranker](Fusion_Ranking.md) with at least one text retriever |
| `query_events` | Event types (required if the question names none), subjects the question left open, narrower cameras or period | R03 event store over P09 events (Ali) |
| `get_summary` | Level, narrower cameras or period | P12 summaries (Ons) through `SummaryStore` |
| `ground_moment` | A clip already found, text to locate | R06 (Gheith Mahmoud) or [R07](Trained_Grounding.md) (Boutheina) through `Grounder` |
| `inspect_clip` | A clip already found, detail to check | [R10 inspector](Clip_Inspection.md) and [private frame source](Private_Frame_Loading.md) (Mohamed Elgheith); live retrieval/wiring pending |

The expected interfaces are in [`ports.py`](../backend/src/recallcam_backend/query/tools/ports.py). `CaptionStore` adds P11 captions to the clips.

## Rules

- **Intent.** The planned cameras, period, subjects and event types always apply. The model can narrow them, never replace or widen them. The original question stays in `Answer.plan`; rewritten text stays in the tool trace.
- **Access.** Each call rebuilds the [R04 scope](Retrieval_Authorization.md) from a fresh catalogue and re-checks its results afterwards. A clip is checked again before it is grounded or inspected.
- **Sensitive attributes.** Text written by the model passes the R02 filter again. An inspection result that fails the filter is withheld.
- **Provenance.** Ranked clips keep their retrievers. Summaries carry no score, because they are read directly. Counts come only from the event store; a count is refused if the searchable revisions change while it runs, or if no event type is given: one passage can record an entry, an exit and zone events, so their total counts neither people nor passages.
- **Missing data.** An unavailable index, text search or summary is a tool error, never an empty result. The loop therefore cannot turn it into `NOT_FOUND`.
- **Period.** Only summaries lying entirely inside the period are used. Grounding windows stay inside it.
- **Inspection.** `verified` says whether the clip supports the user's question, not the model's detailed one. Revocation during inspection withholds the observation as well as the evidence.

`Toolkit.seed(results)` returns captions for first-pass R05 results and lets the model refine them. Pass its value to `AnswerAgent.answer(captions=...)`.

## Status

- 17 December 2026 · [tool tests](../tests/test_agent_tools.py) passed (23 tests, Python 3.12, outside Docker) on the R03 synthetic corpus, with fixture captions, summaries, grounding predictor and inspector, including two runs through the R08 loop with a scripted LLM. Ruff and Black passed for the changed files.
- 19 December 2026 · The same tests pass through the SDK runner, plus [card tests](../tests/test_answer_streaming.py) for several calls, no match and failure.
- 23-24 December 2026 · used by the agent on a real published index, development footage only ([pilot](Answer_Evaluation.md#development-pilot)), with the PostgreSQL caption, summary, event and catalogue stores of the [application runtime](Investigation_Runtime.md). `search_chunks`, `query_events` and the summaries answered. Finding: without an event type, `query_events` added up entries, exits and zone events (19 for 6 passages); the type is now required. `inspect_clip` works when the VLM answers quickly (8 images in 7.7 s, plus 8-11 s to read the original) and otherwise ends with the tools' time. `ground_moment` was too slow to judge on the 6 GB test PC. Search accuracy is not measured.
- Not yet: Boutheina's [`query_events` v2 with areas](Hybrid_Retrieval.md#structured-event-queries-query_events-v2-r03-layer) and [track search](Hybrid_Retrieval.md#track-search-search_tracks-and-get_track-r03-layer) (24 December 2026) are not offered to the model yet.
- The R05 ranker and the grounders take no timeout, so a slow search can exceed the query deadline before the loop regains control.

## P15 catalogue handoff

The [PostgreSQL catalogue callable](Index_Publication.md#catalogue-handoff-to-boutheina-and-ons) is available for the existing R04/R09 dependency. It is exposed by FastAPI as `app.state.catalogue`. This does not enable real tool results or the query route. Live publication is pending P14, and no sample index is substituted for missing records.

## R10 inspector handoff

[R10](Clip_Inspection.md) provides an HTTP-backed implementation of the existing
`ClipInspector` port over supplied candidate frames. R09 compatibility is checked
with synthetic evidence and mocked HTTP. It is not registered in the live query route;
real retrieval, per-question wiring and model verification remain pending. The
[private frame source](Private_Frame_Loading.md) rechecks publication/access, verifies
the original and returns decoded timestamps. Detailed inspection provenance is returned to the direct caller; R13 audit
persistence remains separate work.
