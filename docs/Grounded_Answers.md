# R11 grounded answers (partial)

Owner: Ons (R11). R11 checks the text written by the [R08 loop](Answer_Agent.md), decides when to abstain and starts long questions from the [P12 summaries](Summaries.md).

| Part | Code |
| --- | --- |
| Citation and value checker | [`query/faithfulness.py`](../backend/src/recallcam_backend/query/faithfulness.py) |
| Confidence and threshold | [`query/calibration.py`](../backend/src/recallcam_backend/query/calibration.py) |
| Coarse-to-fine start | `Toolkit.overview()` in [`tools/toolkit.py`](../backend/src/recallcam_backend/query/tools/toolkit.py) |
| Stored summaries | `PostgresSummaries` in [`tools/stores.py`](../backend/src/recallcam_backend/query/tools/stores.py) |
| Prompt | [`answer_agent.v0.7`](../configs/prompts/answer_agent.v0.7.md) |

## What is checked

No model is involved. English, French and Arabic are supported, including `14h23`, `2:23 pm` and Arabic digits.

| Rule | Detail |
| --- | --- |
| Citation | Every sentence cites at least one retrieved clip |
| Described clips | Every cited clip has a caption or summary text, a recorded event, or an inspection. A clip found only by image similarity proves nothing: quiet moments without a caption also look similar |
| Times and dates | They match the bounds, the text or the tracking record of the clips cited **in that sentence**. The asked period may be restated as a period ("between 22:00 and 22:09"), in the plan's bounds or the question's own words, but not given as the time of an observation |
| Numbers | They come from the cited text, an inspection, or a SQL count returned with the cited clips. A counting answer must state the SQL count; the bare number is enough. A count by line, zone, track or sequence may replace the planned one. "Twice" and "مرتين" are read as 2. When the model chose the events to count, the correction asks for their number only if they are exactly what is asked, and for `NOT_FOUND` otherwise |
| Names | Names of cameras, lines and zones are labels: a number inside one ("Entrance 2") is not a claim. Internal names such as `sql_count` or `ZONE_ENTER` are refused |
| Absence | "Nobody entered" is refused unless the cited text also reports an absence. The model must reply `NOT_FOUND` instead |
| Inspection | A sentence cannot rest only on clips that R10 marked as not matching |
| Language and safety | The answer uses the question's language, without protected attributes, faces or internal identifiers |

A rejected text gets one correction, with the list of problems. After that, uncited sentences are removed. If a cited sentence still has a wrong value, that text is discarded. The status is then `EVIDENCE_ONLY`, unless the first attempt already held a supported part.

The model now receives times on the camera's clock. Before, times read from the database in UTC would have appeared one hour early in Tunis.

## Abstention and confidence

- A SQL count of zero gives `NOT_FOUND` without a model call, unless a listed track may be the described person with a colour that P08 could not read. The model cannot reply `NOT_FOUND` when the question's count is positive.
- **Which SQL count answers the question.** The count of the first search is used only when the plan names event types and no other action, and the question names no line or zone and puts no order between several types ("came in, then left"). Otherwise it adds up events of every type, or ignores the action, the place or the order, so it is neither shown to the model nor required in the answer: the model counts one event type with `query_events`, or a sequence with `find_sequence`, or replies `NOT_FOUND`.
- **One reread before abstaining.** If a tool returned clips with a caption (not refuted by verification) and the model replies `NOT_FOUND`, it is asked once to reread those captions; a second `NOT_FOUND` is accepted. This turn does not use the correction budget. Reason: on Gemini, a clip listed first without a caption kept the model on `NOT_FOUND` after a tool returned it with a matching caption ([finding](LLM_Router.md#status)).
- Confidence is a logistic model over three signals of the cited clips: ranking score, number of retrievers, and verification. `fit()` learns it and its abstention threshold from labelled validation answers, at least 30. Below the threshold the answer becomes `NOT_FOUND`, and the clips stay in `other_evidence`.
- **No calibration file exists yet**, so `confidence` is empty and no threshold applies. It needs the R15 validation split and a real ranker. Refit it when the ranker or reranker changes. Counts and answers based only on summaries have no confidence.

## Long periods

For a range summary, `overview()` runs even when the question has no text to search (the usual case) and reads ten-minute summaries up to two hours, hours up to a day, then days. Finer levels fill the uncovered parts, within 24 summaries. The model then looks closer with the tools. If part of the period has no summary, code adds that period to the answer. A gap is reported only when no camera covers it.

```python
answer = agent.answer(
    query_id, plan, kit.tools(), ranked, kit.seed(ranked),
    overview=kit.overview(), cameras=names, timezone="Africa/Tunis",
)
```

## Limits

- The checker proves where values come from, not that the wording is true. "A red bag" for a blue one passes. R17 must measure faithfulness with human labels.
- Not detected: the Arabic dual ("شخصان"), many numbers above sixteen written in words, times in words ("half past three"), and a count attached to the wrong event when both counts returned the same clips.
- Rephrased durations and additions are refused even when correct.
- The R02 sensitive filter matches Arabic fragments inside words, such as "وجه" inside "متوجه" (heading to). Generated text uses a stricter word match. The query filter is unchanged; Boutheina may want to review this.

## Status

- 17 December 2026 · [R11 tests](../tests/test_grounded_answers.py) passed (83 tests) with synthetic evidence and a scripted LLM. The full suite passed on a temporary PostgreSQL 16 database (488 passed, 2 Redis cases skipped). Ruff, Black and the contract check passed.
- Answer accuracy, citation precision and abstention rates are not measured on SurvQA labels yet; see the [development pilot](Answer_Evaluation.md#development-pilot) for a first look.
- 19 December 2026 · `segment_ok` checks each streamed sentence with the same rules as the final answer (citations, numbers and times, language). Only accepted sentences are sent; the full answer is still checked at the end. See [Investigation chat](Investigation_Chat.md#stream).
- 22 December 2026 · reread before abstaining: 4 new tests in `tests/test_answer_agent.py` (reread then answer, second abstention accepted, no reread without a usable caption, the correction stays available). Agent, streaming, grounded answers, investigation, tools and router tests: 217 passed, 2 skipped. On Gemini (`gemini-3.5-flash-lite`, the fixture case that failed 3 of 3): answered with its citation in 2 of 3 runs; in the third the answer named the camera by its identifier (the fixture has no camera name), was refused, and the model abstained. With an unrelated caption the model stayed on `NOT_FOUND` (2 of 2): the reread does not push it to invent.
- 24 December 2026 · rules added after reading answers to real questions ([development pilot](Answer_Evaluation.md#development-pilot)). Each has a test in `tests/test_grounded_answers.py`, `tests/test_answer_agent.py` or `tests/test_investigation.py` that fails on the previous code:
  - a summary question had stopped reading its stored summaries when no text search applied; they are read again;
  - a total of several event types was imposed as the answer (19 for 6 passages); it is now ignored;
  - eight quiet clips without a caption were cited as proof that someone passed; such clips are refused;
  - a correct "6 [c1]" was refused for its language, and "between 22:00 and 22:09" because the recording stops at 22:08:55; both are accepted.
- 24 December 2026 · rules for [tracks, lines and zones](Agent_Tools.md#tracks-lines-and-zones): counts by line, zone or track, times measured by tracking, names of lines and zones, internal names and "twice". Tests in `tests/test_grounded_answers.py`.
- 24 December 2026 · the sum of several event types is no longer given for a question about their order, in the three languages. Test: `test_a_sum_of_events_is_not_the_count_of_a_sequence`.
- Still fragile: a question about a person in a long-sleeved top, when the only person walking towards the camera wears short sleeves. With prompt v0.5, ten replays with recorded tool results all answered "no", then six with the real tools all answered "yes". Prompt v0.6 with tracks said "no" in 10 of 22. The checker cannot see this error: the cited clip exists and its times are right. A second look, which asks the model once to compare the cited captions with the question before a yes or a no, took the right answers from one to three out of four in a first try; a stricter wording made it abstain instead. It is not in the code: the daily quota ended before a question whose answer is yes could be checked.
