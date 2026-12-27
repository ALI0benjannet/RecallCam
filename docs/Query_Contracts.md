# R01 query contracts (version 1.0)

Owner: Boutheina (R01). Status: **frozen on 18 December 2026**, together with the [answer contract](../shared/src/recallcam_shared/contracts/answer.py) agreed with Ons (R08/R11), following the [specification's contract procedure](RecallCam_Cahier_des_Charges.md#8-shared-data-contract). A change needs both owners, a new version and updated fixtures in the same change.

Models live in [`contracts/query.py`](../shared/src/recallcam_shared/contracts/query.py). Every record carries `schema_version: "1.0"` and `producer_version`. Evidence reuses the P01 [`ClipReference`](../shared/src/recallcam_shared/contracts/evidence.py) unchanged. The processing v1 schema bundle is not modified.

| Model | Producer → consumer | Purpose |
| --- | --- | --- |
| `QueryPlan` | R02 planner → R03–R05, R08/R09 | Question type Q1–Q6, language, cameras, resolved time range, visible-appearance subjects, event types, actions, aggregation, search text |
| `QueryRejection` | R02 → R08/R12 | Explicit error (`SENSITIVE_ATTRIBUTE`, `UNRESOLVED_TIME`, …). Sensitive rejections are never retryable |
| `RankedResults` / `RankedCandidate` | R03–R05 → R06/R07, R09–R11 | Fused candidates ranked 1..n by score, each citing a `ClipReference` with per-retriever provenance (`found_by`). Counting plans carry the SQL `count`, or none when a camera in scope cannot record the planned events |
| `GroundedMoment` | R06/R07 → R09/R11 | Moment in recording time, window-relative offsets and absolute time, with score, method and model version |
| `Answer` / `Citation` / `ToolTrace` ([`answer.py`](../shared/src/recallcam_shared/contracts/answer.py)) | R08/R11 → R12, R13, R17 | Status, checked text with `[cN]` markers, cited and other clips, `confidence`, the SQL `count` of a Q2 question, failure code and tool trace (specification §8.2) |

## Rules enforced by validation

- Aggregation follows the question type: Q2 → `count`, Q3 → `summary` (with a time range), Q6 → `exists`, others → `none`.
- Time ranges use offset-aware timestamps and an IANA camera time zone; end is exclusive and follows start. The original expression ("ce matin") is kept.
- Subjects describe visible appearance only (principle P1): clothing colours and carried objects apply to persons.
- Candidates stay inside the planned cameras and time range, and their absolute times match the cited clip. Each retriever appears once in `found_by`.
- Grounded moments lie inside their window, and offsets equal recording time minus window start.
- Answer citations are exactly the clips marked `[cN]` in the text; `ANSWERED`, and only it, carries citations. Each clip may keep the `candidate_id` of the R05 `RankedCandidate` it comes from (empty for clips found without R05, such as summaries).
- `count` belongs to counting plans only. `RankedResults.count` of a question's first ranking is empty for a counting plan whose event types some camera in scope cannot record (ENTRY or EXIT without a line, zone events or DWELL without a zone, and none recorded there) and whose SQL count is 0: that 0 would say nothing. A positive count stays, and the agent counts with its tools (since 26 December 2026, R05 0.3). An answered Q2 question needs it; `NOT_FOUND` allows only `0` or nothing. The number comes from SQL: the R05 count of the initial ranking (`RankedResults.count`), or a `query_events` call, whose `ToolTrace.count` keeps it for the audit. The initial ranking is not a `ToolTrace` entry, so a rule "count equals a traced count" is not enforced yet.

## Fixtures and verification

Synthetic fixtures: [`query_plan`](../tests/contracts/fixtures/query_plan.json), [`query_rejection`](../tests/contracts/fixtures/query_rejection.json), [`ranked_results`](../tests/contracts/fixtures/ranked_results.json), [`grounded_moment`](../tests/contracts/fixtures/grounded_moment.json), [`answer`](../tests/contracts/fixtures/answer.json) (a Q2 answer with its count). They reuse the P01 synthetic recording IDs.

17 December 2026 · `python -m pytest tests/contracts` passed (128 tests, Python 3.13, Pydantic 2.13) outside Docker; Ruff and Black passed for the new files; `contracts.export --check` still matches. Synthetic data only: no planner, retrieval or grounding behaviour is established.

18 December 2026 · Freeze to 1.0: `python -m pytest tests/contracts/test_query.py` passed (40 tests) with the new answer fixture, and the full suite passed outside Docker (see [Feature status](Feature_Status.md)). Synthetic data only.

## Still open

- Whether query contracts get their own exported JSON Schema bundle. Not needed for 1.0.
- Whether the stream events get an exported JSON Schema. Not needed for now: the only reader is our frontend, and the [example stream](../tests/contracts/fixtures/stream.jsonl) is tested.

## Stream events 1.0

Agreed by Boutheina (R01) and Ons (R08/R12) on 19 Dec 2026, in
[`contracts/stream.py`](../shared/src/recallcam_shared/contracts/stream.py) and described in
[Investigation chat](Investigation_Chat.md#stream). `stream_version` is separate from the data
contracts above. Changes from the 0.1 draft: typed final events (`PublicAnswer`,
`QueryRejection`, `Recording`), `step` as a closed list, a stable `tool` key instead of an
English label, an error `code`, consistency rules on `found` and `citations`, and
`validate_stream` for tests.
