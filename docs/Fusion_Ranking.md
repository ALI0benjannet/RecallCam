# R05 fusion and ranking (partial)

Owner: Boutheina (R05). Code: [`query/ranking.py`](../backend/src/recallcam_backend/query/ranking.py). Inputs: [R02 plan](Query_Planning.md), [R04 scope and catalogue](Retrieval_Authorization.md), [R03 retrievers](Hybrid_Retrieval.md). Output: [R01 `RankedResults`](Query_Contracts.md) plus a report of skipped retrievers and dropped hits.

## Pipeline

1. **Routing.** Q2 counting with event types uses SQL events only: the count comes from SQL and the returned clips are supporting evidence. Q2 counting with no event type ("how many people crossed the hall towards the counter?", a path rather than a P09 event) uses every chunk retriever like Q1: its SQL count adds up every event, so the [answer rules](Grounded_Answers.md) do not use it, and the agent needs the clips the question describes. The SQL count is still returned. Q3 summaries use summary vectors (weight 1.0) and BM25 (0.5). Other types fuse SQL events, caption and visual vectors (1.0) and BM25 (0.8). Weights are initial values for the R16 ablations.
2. **Query expansion.** Up to three variants: the original search text first, then single-word English synonym substitutions (person → someone, backpack → bag, entering → walks in…). The planner already writes English search text, so multilingual questions benefit too. Variants share their retriever's weight; SQL runs once because it does not use text.
3. **Visibility.** `filter_visible` (R04) removes deleted, stale and out-of-scope hits before fusion; the reasons are returned for audit (R13).
4. **Reciprocal rank fusion.** Hits of the same window (video, revision, chunks, summary) add `weight / (60 + rank)`. Each candidate keeps every retriever's best rank and score in `found_by`, plus all event IDs.
5. **Reranking (optional).** Any `Reranker` (cross-encoder, or VLM yes/no through R10) rescores the top 30; its score replaces the fused score and the rest stay below it.
6. **Output.** Windows outside the planned range are discarded and partial overlaps are clipped, moving recording and absolute times together. Candidate IDs are deterministic (UUID5 of the window). `low_confidence` is set when nothing is found or the top score is below an uncalibrated placeholder (R11 calibrates it). A counting plan without an event store raises `RankingUnavailable` instead of guessing a number.

`grounding_window(candidate, padding_seconds=30, recording_end=...)` builds the window handed to R06/R07, clamped to the recording.

## Status

- 17 December 2026 · `tests/test_ranking.py` passed (12 tests) on the R03 synthetic corpus, outside Docker. Ruff passed; Black passed for the new files.
- 26 December 2026 · Producer `r05-ranking/0.2`: a count with no event type also searches captions, visual vectors and BM25. Found with question 002 of the [HallWide pilot](HallWide_SurvQA_Pilot.md), once R02 stopped refusing it ("…pendant l'enregistrement ?"): its plan has no event type, so only SQL events searched it. Test: `test_counting_without_event_type_also_searches_the_clips`.
- Not yet: a real reranker, multilingual expansion beyond the English synonym table, Q5 cross-camera queries (needs P08 track outputs from Ali and the privacy rules), weight tuning and Recall@5 (R16).
