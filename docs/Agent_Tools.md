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
| `query_events` | Event types (required if the question names none), a line or a zone by its name, a shortest duration, events or distinct tracks, subjects the question left open, narrower cameras or period | R03 event store over P09 events (Ali) |
| `find_sequence` | Two to four events in order, each with a line or a zone, a shortest duration and who does it; the longest time from the first to the last; one person or different people; narrower cameras or period | R03 event and track stores |
| `search_tracks` | Who was followed, by class, colours and bags, seen at least so long, narrower cameras or period | R03 track store over P08 tracks (Ali) |
| `count_chosen_tracks` | One event type, the tracks that show the person asked about, and the other tracks with this event | The same, and the event store |
| `get_track` | A track already listed: all its events and clips | The same |
| `get_summary` | Level, narrower cameras or period | P12 summaries (Ons) through `SummaryStore` |
| `ground_moment` | A clip already found, text to locate | R06 (Gheith Mahmoud) or [R07](Trained_Grounding.md) (Boutheina) through `Grounder` |
| `inspect_clip` | A clip already found, detail to check | [R10 inspector](Clip_Inspection.md) and [private frame source](Private_Frame_Loading.md) (Mohamed Elgheith); live retrieval/wiring pending |

The expected interfaces are in [`ports.py`](../backend/src/recallcam_backend/query/tools/ports.py). `CaptionStore` adds P11 captions to the clips and finds the chunks of a moment.

## Rules

- **Intent.** The planned cameras, period, subjects and event types always apply. The model can narrow them, never replace or widen them. The original question stays in `Answer.plan`; rewritten text stays in the tool trace.
- **Access.** Each call rebuilds the [R04 scope](Retrieval_Authorization.md) from a fresh catalogue and re-checks its results afterwards. A clip is checked again before it is grounded or inspected.
- **Sensitive attributes.** Text written by the model passes the R02 filter again. An inspection result that fails the filter is withheld.
- **Provenance.** Ranked clips keep their retrievers. Summaries carry no score, because they are read directly. Counts come only from the event store; a count is refused if the searchable revisions change while it runs, or if no event type is given: one passage can record an entry, an exit and zone events, so their total counts neither people nor passages.
- **Missing data.** An unavailable index, text search or summary is a tool error, never an empty result. The loop therefore cannot turn it into `NOT_FOUND`.
- **Period.** Only summaries lying entirely inside the period are used. Grounding windows stay inside it.
- **Inspection.** `verified` says whether the clip supports the user's question, not the model's detailed one. Revocation during inspection withholds the observation as well as the evidence.

## Tracks, lines and zones

Since 24 December 2026 the model can use Boutheina's [event queries v2](Hybrid_Retrieval.md#structured-event-queries-query_events-v2-r03-layer) and [track search](Hybrid_Retrieval.md#track-search-search_tracks-and-get_track-r03-layer). A track is one person or vehicle followed by P08 without interruption. The helpers are in [`tools/tracks.py`](../backend/src/recallcam_backend/query/tools/tracks.py).

- **Given with the question.** `Toolkit.scene()` runs before the first model call. It lists the lines and zones of the cameras and, for at most two hours of camera time and 16 tracks, everyone who may fit the question. The model then knows the exact times and the valid names without a tool call. These tracks appear in `other_evidence` only if a search or a tool also returned them.
- **What a track shows.** One clip cut to the track and to the asked period, its colours and bags, its dated events ("22:00:36 ENTRY Hall crossing"), who else is in the same footage, and the captions of the chunks that show most of it. P08 tracks name no chunk: P11 stores one row per final chunk, so `CaptionStore.during` finds them. A track with neither a chunk nor an event cannot be cited and is left out.
- **Unknown is not different.** P08 leaves a doubtful colour unset. The R03 filters never match an unset colour, so they would hide that person: here only a recorded colour that differs excludes a track. `query_events` still filters in SQL and can miss such a person, so its zero is not imposed when a listed track may be the described one.
- **A caption describes everyone in the picture.** Someone who only stood next to the person looks right too. Before counting one person, code checks that the chosen tracks can be one person: never two in view at once, never two different recorded colours. If they cannot, the refusal gives the best list to use, starting from the tracks filmed alone.
- **Every track with the event is judged.** `count_chosen_tracks` returns a count only when each track with this event is in `tracks` or in `other_tracks`. The refusal names those that are missing, with up to four of their captions. The number itself always comes from SQL.
- **Names and pairs are checked.** An unknown line or zone, a line with ZONE_ENTER, or a duration with ENTRY would match nothing and look like a real zero: each is refused, with the valid values.
- **Short double detections are hidden**: under five seconds, with no colour, bag or event.

Not offered to the model, on purpose: `min_confidence` (it cannot judge a detector score, and the filter would lower counts silently), `group_by` (a grouped count has no place in `Answer.count`) and a `list_areas` tool (the names come with the question).

Limits: tracks are read for at most 24 hours of camera time, 16 at a time (`more_from` says where the list goes on). With six tool calls per question, a crowd cannot be judged completely and the agent abstains. A track is not a person: someone who leaves and comes back, or changes camera, gets a new one. Recognising the described person still depends on the captions and on the model.

## Event sequences

Since 24 December 2026 `find_sequence` offers Boutheina's [ordered event search](Hybrid_Retrieval.md#event-sequences-find_sequence-r03-layer): "came in, then went to the sofa", "left, then came back within five minutes". The model only names the steps. R03 pairs the events and code counts them.

- **One person or several.** With `same_track`, the default, one person or vehicle does all of it without leaving the view. Without it, different people on the same camera may have done it, within ten minutes unless the question gives a limit. The result then says so: nothing shows that the one who left and the one who came in are the same person.
- **What is one time.** On one track, an occurrence starts after the previous one ended: someone who hesitates at the edge of a zone and then leaves made one visit, not two. Between different people, every pair found by R03 is given.
- **Who does each step is settled first.** R03 takes the first event that follows. If it is by someone in another colour, the right one would be missed, so the tracks are chosen before the events are paired.
- **Unknown colours** are listed with a note, but not counted, as in `query_events`. If no occurrence is certain there is no count: it would look like a real zero.
- **Planned events.** At least one step has an event type of the question; the others only ask for fewer of those events. A step about another class than the question's is refused.
- **What is shown.** The whole track as one clip, with the exact times of the events in the sequence, and `found`: each occurrence in order ("22:02:18 EXIT Hall crossing, then 22:02:20 ZONE_ENTER Sofa"), the first 16.

The limits of tracks apply: 24 hours of camera time, and a new track for someone who leaves and comes back. The tool cannot follow someone known only by a detail of the captions, such as a print on a shirt.

`Toolkit.seed(results)` returns captions for first-pass R05 results and lets the model refine them. Pass its value to `AnswerAgent.answer(captions=...)`.

## Status

- 17 December 2026 · [tool tests](../tests/test_agent_tools.py) passed (23 tests, Python 3.12, outside Docker) on the R03 synthetic corpus, with fixture captions, summaries, grounding predictor and inspector, including two runs through the R08 loop with a scripted LLM. Ruff and Black passed for the changed files.
- 19 December 2026 · The same tests pass through the SDK runner, plus [card tests](../tests/test_answer_streaming.py) for several calls, no match and failure.
- 23-24 December 2026 · used by the agent on a real published index, development footage only ([pilot](Answer_Evaluation.md#development-pilot)), with the PostgreSQL caption, summary, event and catalogue stores of the [application runtime](Investigation_Runtime.md). `search_chunks`, `query_events` and the summaries answered. Finding: without an event type, `query_events` added up entries, exits and zone events (19 for 6 passages); the type is now required. `inspect_clip` works when the VLM answers quickly (8 images in 7.7 s, plus 8-11 s to read the original) and otherwise ends with the tools' time. `ground_moment` was too slow to judge on the 6 GB test PC. Search accuracy is not measured.
- 24 December 2026 · lines, zones, durations and tracks. [Track tool tests](../tests/test_track_tools.py) (28) on a synthetic minute with someone filmed alone, next to another person and with an unread colour; agent, checker and question workflow tests extended; the chunk lookup is tested on PostgreSQL ([`test_caption_stage.py`](../tests/test_caption_stage.py)). The agent was also replayed on the real HallSeg index, development footage only: see the [pilot](Answer_Evaluation.md#replays-with-the-track-tools). `scripts/check.py` passed: 1,612 Python tests, 3 skipped, 10 frontend tests and the production build. Not checked: the new tools through the whole application, long periods, several cameras and crowds.
- 24 December 2026 · [`find_sequence`](#event-sequences): 14 tests on the same synthetic minute, one of them through the agent with a scripted model. Called without a model on the real HallSeg index, development footage only, it gave the numbers read by hand in the events: out through the hall line, then into the sofa zone, 2; in and out of that zone, 3; out and back on one track, 1. Each call took less than a second. Not checked: whether Gemini chooses the tool and its steps well, because the daily quota was used up.
- 24 December 2026 · `scripts/check.py` with `find_sequence`: 1,649 Python tests passed and 3 skipped, then it stopped on one failure outside R09. `test_email_is_worker_only_private_and_retried_without_duplicate_in_app` (R14) fails in the same way without this change: PostgreSQL's `now()` stays at the start of the test's transaction and the test allows one second, too short on this PC. With five minutes it passed 3 times out of 3. The steps that the check had not reached, 10 frontend tests, the type check and the production build, passed when run separately.
- 25 December 2026 · The R14 retry test now backdates the email attempt by five minutes (`tests/test_standing_queries.py`), and the R03 cold-start wait was added for the first dense query. Full local gate passed: 1,664 Python tests, 3 skipped, 10 frontend tests, type check, production build and disposable cleanup. The real cached-model cold-start question was not rechecked.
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
