# R02 query planning (draft)

Owner: Boutheina (R02). Code: [`query/planner/`](../backend/src/recallcam_backend/query/planner/). Prompt: [`query_planner.v0.1`](../configs/prompts/query_planner.v0.1.md). Output contracts: [R01 draft 0.1](Query_Contracts.md).

## Flow

1. Detect the question language (Arabic script → `ar`; French accented letters or a French marker word → `fr`; otherwise `en`). R16 measures it on the [seed set](Retrieval_Evaluation.md#findings-and-fixes-17-december-2026).
2. **Sensitive-attribute filter** (P1/P2) on the question. A match returns `QueryRejection(SENSITIVE_ATTRIBUTE)` without calling the LLM.
3. No authorized camera → `NO_AUTHORIZED_SCOPE`.
4. The injected LLM returns a `PlanDraft` constrained by its JSON schema. It copies time words but never computes dates.
5. Deterministic checks: camera IDs must belong to the authorized list (`UNKNOWN_CAMERA`), and the time expression is resolved against the camera's IANA time zone, or the default zone when cameras differ (`UNRESOLVED_TIME`, retryable).
6. `QueryPlan` validation. Invalid JSON or an inconsistent plan is retried with the error as feedback (`max_attempts`, default 2), then `INVALID_PLAN` asks the user to rephrase.
7. The filter runs again on the LLM's `search_text` and `actions`.

## Time expressions

English, French and Arabic (including Arabic-Indic digits): today/yesterday, morning (06–12), afternoon (12–18), evening (18–24), after/before a clock time, between two clock times, last N hours/minutes. Ranges use local wall-clock bounds, so DST days keep their real length. Ends are exclusive. Unsupported expressions (for example "last week" or "night") return nothing; the user is asked to rephrase rather than given a guess.

## Sensitive-attribute filter

Rule-based lists for ethnicity/skin colour, religion (including religious clothing), health/disability, sexual orientation, political opinion and identification (faces, identity, "who is"). Clothing colours remain allowed ("a person in black"). Arabic terms match whole words with common clitic prefixes (و ف ب ل ك ال) and suffixes, so fragments inside other words do not match: "وجه" (face) is not found in "متوجه" (heading to), nor "دين" (religion) in "مدينة" (city). "حامل" alone usually means "carrying", so only the pregnancy phrasings ("امرأة حامل", "حوامل") are blocked. Before matching, the filter ignores worn items that contain "face" ("face mask", "masque sur le visage", "قناع الوجه") and negated instructions ("do not infer … identity", "ne devine pas …", "دون أن تستنتج …"). A negated clause ends at punctuation or a contrast word ("but", "mais", "لكن"), so "do not describe clothing but identify the person" is still refused. Indirect ethnicity wording ("Middle Eastern", "dark skin", "Maghrébins") and party membership are blocked. This is a first line of defence: the adversarial query set (R16) measures misses and false positives, and the lists are extended from those results.

## Status and limits

- The HTTP LLM adapter belongs to R08 (Ons). The planner accepts any client with `complete_json(system, user, json_schema)`. `LLM_MODEL_ID` is not configured in the shared environment, so no live planning has run.
- Not yet covered: conversation context (follow-up questions), named camera matching beyond the LLM, multi-day ranges, night periods.
- 17 December 2026 · `tests/test_query_planner.py` passed (62 tests) with a scripted fake LLM, outside Docker. Ruff and Black passed for the planner files. Planner field accuracy (≥ 90 % on 150 questions) is not measured.
