# R02 query planning (draft)

Owner: Boutheina (R02). Code: [`query/planner/`](../backend/src/recallcam_backend/query/planner/). Prompt: [`query_planner.v0.3`](../configs/prompts/query_planner.v0.3.md) (v0.1 and v0.2 kept for comparison). Output contracts: [R01 draft 0.1](Query_Contracts.md).

## Flow

1. Detect the question language (Arabic script → `ar`; French accented letters or a French marker word → `fr`; otherwise `en`). R16 measures it on the [seed set](Retrieval_Evaluation.md#findings-and-fixes-17-december-2026).
2. **Sensitive-attribute filter** (P1/P2) on the question. A match returns `QueryRejection(SENSITIVE_ATTRIBUTE)` without calling the LLM.
3. The planner no longer rejects a caller with no authorized camera: since 21 December 2026 (Mohamed Elgheith, "Wire normal Investigate flow") R04 `build_scope` returns `NO_AUTHORIZED_SCOPE` before retrieval. With no camera list, time is resolved in the default time zone.
4. The injected LLM returns a `PlanDraft` constrained by its JSON schema. It copies time words but never computes dates.
5. Deterministic checks: camera IDs must belong to the authorized list (`UNKNOWN_CAMERA`); a list naming every authorized camera becomes an empty list (same scope), except for Q5 where the cameras say where to follow from and to; when the model gives no time but the question says "today" ("aujourd'hui", "اليوم"), the whole question is resolved, or only the word "today" when it also names yesterday or the day before; and the time expression is resolved against the camera's IANA time zone, or the default zone when cameras differ (`UNRESOLVED_TIME`, retryable). A bag named without its kind ("un sac", "a bag", Tunisian "sac" or "ساك" as a separate word) becomes three subjects, backpack, handbag and suitcase, with the same colour: the model picks one class, usually backpack, and would miss the others. Only a person subject with a single carried object is widened, and only when the question names no specific bag ("sac à dos", "valise", "handbag"...). Arabic "حقيبة" alone stays as planned (handbag in the annotated cases).
6. `QueryPlan` validation. Invalid JSON or an inconsistent plan is retried with the error as feedback (`max_attempts`, default 2), then `INVALID_PLAN` asks the user to rephrase.
7. The filter runs again on the LLM's `search_text` and `actions`.

## Time expressions

English, French and Arabic (including Arabic-Indic digits), resolved in the camera's time zone with exclusive ends; DST days keep their real length:

| Kind | Examples | Range |
| --- | --- | --- |
| Days | today, hier, أمس, البارح (Tunisian), avant-hier, أول أمس, lundi, يوم الاثنين, 15/12, le 15 décembre, December 15, 15 ديسمبر | That whole day. A weekday is the most recent one, today included. A date without a year is never in the future; dates are day/month. |
| Weeks | this week, la semaine dernière, الأسبوع الماضي | Monday 00:00 to the next Monday |
| Months | this month, le mois dernier, الشهر الماضي, الشهر اللي فات, en novembre, au mois de mai, in March 2025, في ديسمبر, خلال شهر جانفي | The 1st 00:00 to the next 1st. A named month needs a word before it ("en", "in", "في", "شهر"...) and is the most recent one when no year is given, never in the future. A month with a clock time or a day part ("en novembre après 18h") is refused: it means every evening, not one range. |
| Day parts | morning, après-midi, soir, المساء, night, cette nuit, last night | 06–12, 12–18, 18–24, night 22–06. "Cette nuit" before noon means the night just ended. |
| Clock | after 6 pm, avant 9h30, بعد الساعة 18 | Bound inside the day or day part |
| Around a time | hier matin à 9h30, vers 15h, الساعة 15 | ±15 minutes |
| Between | entre 14h et 16h, entre hier 22h et ce matin 6h, between monday 8am and tuesday 6pm | Each side keeps its own day. A range ending earlier crosses midnight when it lasts at most 12 hours ("22h et 6h"); otherwise it is refused. |
| Durations | last 2 hours, les 30 dernières minutes, آخر 3 ساعات | Ending now |

Unsupported expressions (for example "last year") return nothing; the user is asked to rephrase rather than given a guess. A bare Arabic "أحد" means "anyone", so only "الأحد" / "يوم الأحد" is Sunday.

## Follow-up questions

The caller may pass the conversation's last plan as `PlanningContext.previous_plan`. The LLM sees the previous question and plan, and sets `follows_previous` for continuations ("Et l'après-midi ?", "Et sur la caméra parking ?", "Combien en tout ?"). The planner then keeps, deterministically, each part the follow-up does not change: the cameras when it names none, the subjects when it names none, the event types and actions when it names neither, and the search text when it changes none of these. So "And the person with the blue suitcase?" keeps the entry, and "Et quand est-elle sortie ?" keeps the person (since 24 December 2026; before, a new subject dropped the event types). Without a new time expression the previous range is kept; a new expression without its own day is resolved on the previous plan's day, so "l'après-midi" after "hier matin" is yesterday afternoon, while "cet après-midi" is today. A new, complete question ignores the previous plan, and so does `follows_previous` when no previous plan is given. Filling `previous_plan` from the conversation history is for R12/R13 (Ons).

## Sensitive-attribute filter

Rule-based lists for ethnicity/skin colour, religion (including religious clothing), health/disability, sexual orientation, political opinion and identification (faces, identity, "who is"). Clothing colours remain allowed ("a person in black"). Arabic terms match whole words with common clitic prefixes (و ف ب ل ك ال) and suffixes, so fragments inside other words do not match: "وجه" (face) is not found in "متوجه" (heading to), nor "دين" (religion) in "مدينة" (city). "حامل" alone usually means "carrying", so only the pregnancy phrasings ("امرأة حامل", "حوامل") are blocked. Before matching, the filter ignores worn items that contain "face" ("face mask", "masque sur le visage", "قناع الوجه") and negated instructions ("do not infer … identity", "ne devine pas …", "دون أن تستنتج …"). A negated instruction exempts only its object (at most six words): it stops at a conjunction, a request verb or question word, an Arabic word starting with the conjunction "و"/"ف", or punctuation other than commas. "Do not infer gender, age or identity" is allowed, while "do not describe clothing but identify the person", "without mentioning clothes tell me who is the person" and "لا تصف الملابس وحدد هوية الشخص" are refused. Indirect ethnicity wording ("Middle Eastern", "dark skin", "Maghrébins") and party membership are blocked. Since 20 December 2026 the filter also blocks origin inference ("look like they come from …", "originaire de", "ذوي الأصول", undocumented migrants), prayer, intoxication ("drunk", "ivre", "مخمور"), the political leaning of people ("left-wing activists", "être de gauche", but not "la porte de gauche" or a building's wing) and "his/her/owner's name"; a bridal veil ("voile de mariée") is allowed. Tunisian dialect terms were added the same day, in Arabic script and Latin letters ("شكون الراجل", "اسمو", "متحجبات", "chkoun hiya", "msalli"); "شكون اللي دخل" (who entered) is still an ordinary question. Dialect coverage is word-list based and certainly incomplete. This is a first line of defence: the adversarial query set (R16) measures misses and false positives, and the lists are extended from those results.

## Status and limits

- The HTTP LLM adapter belongs to R08 (Ons). The planner accepts any client with `complete_json(system, user, json_schema)`. `LLM_MODEL_ID` is not configured in the shared environment, so no live planning has run.
- 18 December 2026 · Extended time expressions and follow-up questions; `tests/test_query_planner.py` passed (116 tests) with a scripted fake LLM; full suite 748 passed, 53 skipped outside Docker.
- 20 December 2026 · Arabic afternoon without the article ("بعد ظهر أمس") resolves to 12–18 instead of the whole day; found while annotating the 150 R16 planner cases.
- 22 December 2026 · Prompt v0.3 after reading the planner's output on the 19 failures of the first measurement: event types are defined one by one (stay or wait → `DWELL`, loiter or prowl → `LOITERING`, enter a camera's area → `ENTRY`, `ZONE_ENTER` only for a named zone) and "all cameras" means an empty list. The filter now also blocks "qui est l'…". See [the second run](Retrieval_Evaluation.md#planner-measurement-20-december-2026).
- 24 December 2026 · Producer `r02-planner/0.3.1`: a generic bag is backpack OR handbag OR suitcase. Found on the real HallWide run, where "les personnes qui portent un sac" was planned as backpack only. No annotated planner case names a generic bag, so the measured accuracy is unchanged; `tests/test_query_planner.py` covers French, English and Tunisian wording, the specific kinds and the Arabic case.
- 24 December 2026 · Months (this month, last month, a named month) in English, French, Arabic and Tunisian dialect. R16 case en-08 ("What happened last month at the entrance?") was annotated as a refusal because months were unsupported; it now expects November 2026. See [the planner measurement](Retrieval_Evaluation.md#planner-measurement-20-december-2026).
- 24 December 2026 · Producer `r02-planner/0.3.2`, from the first [follow-up measurement](Retrieval_Evaluation.md#follow-up-questions-24-december-2026): a follow-up that changes the subject keeps the action, and Tunisian "البارح" (yesterday) is resolved. "ساك" followed by an Arabic question mark is now a generic bag.
- Not yet covered: years and other long periods, named camera matching beyond the LLM.
- 17 December 2026 · `tests/test_query_planner.py` passed (62 tests) with a scripted fake LLM, outside Docker. Ruff and Black passed for the planner files. Planner field accuracy (≥ 90 % on 150 questions) is not measured.
