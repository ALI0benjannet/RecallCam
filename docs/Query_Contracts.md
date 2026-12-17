# R01 query contracts (draft 0.1)

Owner: Boutheina (R01). Status: **draft**, not frozen. The answer and citation format still needs agreement with Ons (R08/R11) before freezing, following the [specification's contract procedure](RecallCam_Cahier_des_Charges.md#8-shared-data-contract).

Models live in [`contracts/query.py`](../shared/src/recallcam_shared/contracts/query.py). Every record carries `schema_version: "0.1"` and `producer_version`. Evidence reuses the P01 [`ClipReference`](../shared/src/recallcam_shared/contracts/evidence.py) unchanged. The processing v1 schema bundle is not modified.

| Model | Producer → consumer | Purpose |
| --- | --- | --- |
| `QueryPlan` | R02 planner → R03–R05, R08/R09 | Question type Q1–Q6, language, cameras, resolved time range, visible-appearance subjects, event types, actions, aggregation, search text |
| `QueryRejection` | R02 → R08/R12 | Explicit error (`SENSITIVE_ATTRIBUTE`, `UNRESOLVED_TIME`, …). Sensitive rejections are never retryable |
| `RankedResults` / `RankedCandidate` | R03–R05 → R06/R07, R09–R11 | Fused candidates ranked 1..n by score, each citing a `ClipReference` with per-retriever provenance (`found_by`). Counting plans carry the SQL `count` |
| `GroundedMoment` | R06/R07 → R09/R11 | Moment in recording time, window-relative offsets and absolute time, with score, method and model version |

## Rules enforced by validation

- Aggregation follows the question type: Q2 → `count`, Q3 → `summary` (with a time range), Q6 → `exists`, others → `none`.
- Time ranges use offset-aware timestamps and an IANA camera time zone; end is exclusive and follows start. The original expression ("ce matin") is kept.
- Subjects describe visible appearance only (principle P1): clothing colours and carried objects apply to persons.
- Candidates stay inside the planned cameras and time range, and their absolute times match the cited clip. Each retriever appears once in `found_by`.
- Grounded moments lie inside their window, and offsets equal recording time minus window start.

## Fixtures and verification

Synthetic fixtures: [`query_plan`](../tests/contracts/fixtures/query_plan.json), [`query_rejection`](../tests/contracts/fixtures/query_rejection.json), [`ranked_results`](../tests/contracts/fixtures/ranked_results.json), [`grounded_moment`](../tests/contracts/fixtures/grounded_moment.json). They reuse the P01 synthetic recording IDs.

17 December 2026 · `python -m pytest tests/contracts` passed (128 tests, Python 3.13, Pydantic 2.13) outside Docker; Ruff and Black passed for the new files; `contracts.export --check` still matches. Synthetic data only: no planner, retrieval or grounding behaviour is established.

## Open points for agreement

- Answer/citation record (`citations[]` with `id`, `score`, `found_by`, `verified`, plus `confidence`, `status`, `latency_ms`, as in specification §8.2) — to define with Ons.
- Whether query contracts get their own exported JSON Schema bundle.
