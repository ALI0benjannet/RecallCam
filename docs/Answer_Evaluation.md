# R17 answer evaluation (partial)

Owner: Ons (R17). Code: [`query/evaluation/answer_eval.py`](../backend/src/recallcam_backend/query/evaluation/answer_eval.py). It scores the system's answers against the verified [SurvQA](SurvQA.md) questions (R15), for metric M6 of the specification (section 11).

**No real answer has been scored yet.** It needs verified SurvQA questions, a published index and a served language model.

## How to run it

1. Export the questions: `python -m recallcam_backend.query.evaluation.survqa export --split validation --output items.jsonl`. Use `test` only once the test split is frozen, and only for the final figures. `development` exports the pilot questions on development footage: use them to try the system, never as reported results.
2. Ask every question to the system and keep one run per question in `runs.jsonl`. `answer_eval.collect(investigator, items, caller, ...)` does it through the [streamed chat](Investigation_Chat.md#stream) and measures what the user sees; `answer_eval.write_runs` saves the file. Each run keeps the final outcome and timings, never the streamed text.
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

## Status

- 19 December 2026 · [`tests/test_answer_eval.py`](../tests/test_answer_eval.py) passes with invented questions and runs: every rule above, the targets, the command line, and runs collected through the real question workflow with a scripted model. Full suite outside Docker: 857 passed.
- The test found that the last sentence of an answer was only shown with the final answer, never streamed. It is now checked and sent when the model finishes its message.
- Not done: real figures, the LLM-proposed verdicts with human check, the ablations of section 11.1 (baseline LLM against agent, with and without summaries) and the stretch public long-video benchmark. They need the system running on real footage.
