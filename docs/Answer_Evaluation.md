# R17 answer evaluation (partial)

Owner: Ons (R17). Code: [`query/evaluation/answer_eval.py`](../backend/src/recallcam_backend/query/evaluation/answer_eval.py). It scores the system's answers against the verified [SurvQA](SurvQA.md) questions (R15), for metric M6 of the specification (section 11).

**No reportable figure exists yet.** They need the reviewed SurvQA validation split on a published index. Only a [development pilot](#development-pilot) ran, to find defects.

## How to run it

1. Export the questions: `python -m recallcam_backend.query.evaluation.survqa export --split validation --output items.jsonl`. Use `test` only once the test split is frozen, and only for the final figures. `development` exports the pilot questions on development footage: use them to try the system, never as reported results.
2. Ask every question to the system and keep one run per question in `runs.jsonl`. `answer_eval.collect(investigator, items, caller, ...)` does it through the [streamed chat](Investigation_Chat.md#stream) and measures what the user sees; `answer_eval.write_runs` saves the file. Each run keeps the final outcome and timings, never the streamed text.
   On the running application, one command does it inside the backend container, with the app's own database, indexes and models:
   `docker compose exec backend python -m recallcam_backend.query.evaluation.collect --user EMAIL --camera citic-hallseg="HallSeg" --only ons-`.
   `--camera` pairs each SurvQA camera with the app camera that holds its recording. Each question is asked on its cameras over its camera-day period, so "22:00" resolves on the recording's date (one second is added at the end, because camera-days are written to the second). Without `--items`, it exports the development split itself, unreviewed questions included. Items and runs go to `configs/evaluation/local/` (git-ignored), readable on the host for step 4. It first waits for the query encoders (`--warm-up`, 300 s): the normal runtime now waits boundedly for a cold encoder on its first dense retrieval ([cold start](Hybrid_Retrieval.md) found by Boutheina), but `collect` keeps its longer evaluation warm-up and refuses to measure without dense search unless `--allow-partial-search`. `--pause` spaces the questions for a provider limited per minute. Each run is saved as soon as it ends: after an interruption, `--resume` keeps the saved answers and asks only the questions that are missing or failed, with the same code and settings. The progress line gives the reason of a failed answer.
   With 6 GB of RAM or less, stop the services the questions do not need (`worker`, `front`) first: when Docker swaps, every encoder call takes seconds and the latencies mean nothing.
3. For free-text questions, two people read the answers and fill `judgements.csv` with `id` and `correct` (`yes` or `no`). An LLM may propose a verdict, but a person checks it (specification M6).
4. Score: `python -m recallcam_backend.query.evaluation.answer_eval --items items.jsonl --runs runs.jsonl --judgements judgements.csv`. Add `--details` for one line per question.

## Rules

| Case | Right when |
| --- | --- |
| Unanswerable question | The system says `NOT_FOUND` |
| Answerable question answered `NOT_FOUND` | Never (a false "not found") |
| Q2 count | `Answer.count` equals the label |
| Other types, Q6 included | A person judges the text. SurvQA labels a Q6 "no" with the moment that proves it, so it is answerable. Without a judgement, the question is listed as `unjudged` and left out of the accuracy |
| Refusal, error, stopped or missing run | Never |

- **Citation precision:** a cited clip is right when it is on the labelled camera and its interval has IoU ≥ 0.5 with a labelled interval. `citation_overlap` only asks for an overlap, which is fairer for a short clip inside a long event. The camera comes from the run's `recordings` field, as in the chat; without it, only times are compared and the run says so.
- **Unsupported answers (faithfulness):** share of answers that answer an unanswerable question or cite a clip that overlaps no labelled evidence. This is a lower bound: a wrong sentence about the right clip is found only by the judgement.
- **Languages:** accuracy per language, and whether the answer used the question's language.
- **Latency and streaming:** median and 90th percentile of the total time, median time to the first checked sentence, share of answers with a reset (a correction or a tool call after text was shown), and interrupted runs.

## Report

`metrics` holds the figures below, `by_language` and `by_type` the accuracy per group, `targets` where each M6 figure stands (`target`, `minimum`, `below minimum` or `not measured`), and `unjudged` the questions that still need a person.

| Metric | Minimum | Target |
| --- | --- | --- |
| `accuracy` | ≥ 60 % | ≥ 75 % |
| `citation_precision` | ≥ 85 % | ≥ 90 % |
| `unsupported_answers` | ≤ 5 % | ≤ 2 % |
| `correct_not_found` | ≥ 80 % | ≥ 90 % |
| `median_latency_s` | ≤ 8 s | ≤ 5 s |

Also reported: `false_not_found`, `citation_overlap`, `language_match`, `unanswerable_share` (SurvQA needs at least 15 %), `p90_latency_s`, `median_first_text_s`, `answers_with_reset`, `interrupted` and `rejected`. Refusals of sensitive questions are measured by R16 ([`sensitive_eval`](Retrieval_Evaluation.md)); here, a refused SurvQA question is simply a wrong answer.

## Development pilot

23-24 December 2026. Nine of Ons's questions on HallSeg (8 min 54 s of [CITIC development footage](CITIC_Development_Footage.md)), asked by `collect` to the real application: published index, live tools, `gemini-3.5-flash-lite` (free tier, router off). **These are not results.** The same questions served to find the defects and to write the prompt, nobody else has reviewed their labels yet, the free-text answers were not judged by two people, and each measurement asks each question once.

| Question | Expected | 23 Dec, before | 23 Dec, first fixes | 24 Dec, main merged | 24 Dec, last run |
| --- | --- | --- | --- | --- | --- |
| `ons-001` Q1, English | first passage | right | right | right | right |
| `ons-002` Q2, French | 6 passages | no answer | right | no answer | out of time |
| `ons-003` Q6, Arabic | yes | right | right | right | right |
| `ons-004` Q4, English | 2 passages | right | right | right | 1 of 2 |
| `ons-005` Q1, French | unanswerable | abstains | abstains | abstains | abstains |
| `ons-006` Q4, Arabic | unanswerable | error | abstains | abstains | abstains |
| `ons-007` Q3, English | summary | summaries unread | to judge | to judge | to judge |
| `ons-009` Q2, Arabic | 3 passages of one person | no answer | abstains | abstains | abstains |
| `ons-010` Q6, English | no | wrong person | no | wrong "yes" | no |

The prompt of the last run had one more sentence, removed afterwards because the replays below were right more often without it.

Defects found and fixed, each with a test that fails on the previous code:

- Summary questions no longer read their stored summaries (since 21 December): the summaries are read again, even with no text to search.
- A total of several event types was imposed as the answer (19 for 6 passages): `query_events` needs one event type, and the planned count is used only when it is what the question asks.
- One slow tool used all the time and the question ended without an answer: the last quarter of the deadline is kept for writing.
- Gemini sends several tool calls in one turn, without number and with the same id, and the SDK merged them into one unreadable call: they are separated.
- Quiet clips without a caption were cited as proof: they are refused.
- Right answers were refused for their form (a bare number in French; a period slightly longer than the recording): they are accepted.

What stays open:

- **Answers vary between runs**, even at temperature 0. Identical runs made in the same minutes tend to agree with each other, so a few repeats say less than they seem. The agent alone was replayed on the clips already found, with the final prompt and `QUERY_REASONING_EFFORT=low`: `ons-002` answered 6 in 8 of 8 replays, `ons-010` "no" in 10 of 10, `ons-006` abstained in 4 of 4, `ons-009` never gave a number in 4, `ons-001`, `ons-003` and `ons-005` stayed right (2 or 3 each), and `ons-004` gave both passages in 3 of 9 and only the first in the others: the caption of the second does not mention the doors. Without the short reasoning, `ons-002` was right in 2 of 3 and `ons-010` in 2 of 5.
- **Counting one described person** (`ons-009`) is not possible from events alone: the agent abstained in every run above. The track tools now answer it ([replays](#replays-with-the-track-tools)).
- **Times mean nothing on this PC** (6 GB, swapping): 6 s to 4 min per question. A running search is not interrupted, so `ons-002` ended out of time after 4 minutes. With the grounding service stopped, `ground_moment` still spent 40 s reading the video before failing.

### Replays with the track tools

24 December 2026, after the pilot. The agent alone was run outside the application with prompt v0.6 and the [track tools](Agent_Tools.md#tracks-lines-and-zones), on the same published HallSeg index, starting from the clips of the last run. Its tools read the real events, tracks, captions, summaries and text index; dense search, grounding and inspection were off. **These are not results either**: same questions, same footage, few repeats.

| Question | Replays | Answers |
| --- | --- | --- |
| `ons-001`, `ons-003`, `ons-004` | 2 each | right |
| `ons-002` | 2 | 6, right |
| `ons-005`, `ons-006` | 2 each | abstains, right |
| `ons-007` | 2 | to judge |
| `ons-009` | 4 | 3 with the right three passages, 27-47 s |
| `ons-010` | 22 | "no" in 10, wrong "yes" in 12 |

- `ons-009` needed code, not a better prompt. The caption of a scene describes everyone in it, so the model first chose the person standing next to the right one (4 passages, or 3 with a wrong one). It is right since the tool refuses tracks that cannot be one person and asks for a decision on every track with the event.
- An invented question about anyone (passages of someone in a face mask, 6 expected) gave 6 in 4 of 5 replays and 5 in the other.
- `ons-010` changes from one batch to the next, also with prompt v0.5: "no" in 10 of 10 [earlier replays](#development-pilot) with recorded tool results, then in 0 of 6 with the real tools. Do not read these figures as an effect of the track tools. See [what stays fragile](Grounded_Answers.md#status).
- The free tier stops at 500 requests a day for each project and model: these replays reached it.

## Status

- 19 December 2026 · [`tests/test_answer_eval.py`](../tests/test_answer_eval.py) passes with invented questions and runs: every rule above, the targets, the command line, and runs collected through the real question workflow with a scripted model. Full suite outside Docker: 857 passed.
- The test found that the last sentence of an answer was only shown with the final answer, never streamed. It is now checked and sent when the model finishes its message.
- 24 December 2026 · `collect` asked nine development questions to the real application ([pilot](#development-pilot)); its tests ([`tests/test_answer_collect.py`](../tests/test_answer_collect.py)) cover the question's cameras and period, the wait for the encoders, saving after each answer and `--resume`. `scripts/check.py` passed: 1,539 Python tests, 3 skipped, 10 frontend tests and the production build.
- Not done: real figures, the LLM-proposed verdicts with human check, the ablations of section 11.1 (baseline LLM against agent, with and without summaries) and the stretch public long-video benchmark. They need the system running on real footage.
