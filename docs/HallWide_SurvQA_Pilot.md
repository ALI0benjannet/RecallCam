# HallWide SurvQA pilot responses — 25 December 2026

Owner: Mohamed Elgheith. Ten draft [SurvQA](SurvQA.md) questions on the only recording
in the local application, asked through the authenticated backend API. This is a
development pilot, not a reportable R17 result: the labels come from the user-supplied
Gemini description of the clip (relative 00:00–02:50), not from a frame-by-frame check,
and nobody has reviewed them.

## Recording and method

| Item | Value |
| --- | --- |
| Recording | `HallWide` camera, `HallWide.mp4`, 172.736 s, SHA-256 `94cb407b…c4` (`capture1-HallWide`) |
| App period | `2026-12-01T23:00:00Z`–`2026-12-01T23:02:52.736Z` (`Africa/Tunis`, 00:00:00–00:02:52 on 2 December) |
| API | `POST /api/auth/login` for a JWT, then `POST /api/queries` with the bearer token, `camera_ids=[HallWide]`, the full recording period and purpose `SurvQA evaluation (R17)` |
| Runs | 10 questions, asked once each in order; responses streamed as NDJSON, final outcomes checked with `GET /api/queries/{query_id}` |

Question labels follow the [SurvQA guide](SurvQA.md): 4 English, 3 French, 3 Arabic;
8 answerable and 2 unanswerable; 6 `single_hop` and 4 `multi_hop`; types Q1, Q2, Q3,
Q4 and Q6 (no Q5 because only one camera has this recording). Evidence uses the
`citic-dev-hallwide` camera-day clock, which is `22:00:00` plus the relative clip offset.
The app answers in its own recording clock; citations below give relative seconds from
the recording start and the absolute UTC interval.

Raw local artifacts are in `configs/evaluation/local/mohamed-hallwide-pilot/`
(git-ignored): `questions.csv` in the SurvQA column format, `runs.jsonl` with stream
events, `details.json`, per-question stream files and `runs.json`.

## Results

| ID | Type / language | Draft expected (from description) | Agent outcome | Citations and exact response | Wall time |
| --- | --- | --- | --- | --- | --- |
| `mohamed-elgheith-001` | Q1, en, answerable | Person in dark long-sleeved top with handheld device reaches reception counter, 22:00:08–22:00:12 | `NOT_FOUND` | No citation; 21 other-evidence clips. “No matching evidence found in the indexed period.” | 7.8 s |
| `mohamed-elgheith-002` | Q2, fr, answerable | 2 people go towards the reception counter (22:00:08–22:00:12 and 22:00:36–22:00:42) | Rejected in planning (`UNRESOLVED_TIME`) | “Je n'ai pas compris la période demandée. Essayez « aujourd'hui après 18h » ou « entre 14h et 16h ».” | 1.2 s |
| `mohamed-elgheith-003` | Q1, fr, answerable | Person in dark graphic T-shirt with light print first enters from lower-left edge, 22:00:26–22:00:34 | `ANSWERED` (wrong time/person) | `c5`: 0.0–10.0 s (`2026-12-01T23:00:00Z`–`23:00:10Z`), caption describes a black top/grey trousers entering from bottom left. “La personne est entrée pour la première fois dans le hall depuis le bord inférieur gauche à 00:00:00 [c5].” | 8.9 s |
| `mohamed-elgheith-004` | Q4, en, answerable | Two passages from rear glass corridor to lower-left foreground: 22:02:08–22:02:20 and 22:02:38–22:02:50 | `NOT_FOUND` | No citation; 20 other-evidence clips, including relevant later clips. “No matching evidence found in the indexed period.” | 6.0 s |
| `mohamed-elgheith-005` | Q6, en, answerable, value `yes` | Yes: first person exits behind glass office wall 22:00:14–22:00:18, before dark graphic T-shirt enters 22:00:26–22:00:34 | `ANSWERED` (wrong verdict/evidence) | `c21`: 7.2–20.0 s (`23:00:07.2Z`–`23:00:20Z`); `c3`: 152.0–162.0 s (`23:02:32Z`–`23:02:42Z`, caption describes a person in a dark graphic T-shirt entering from the rear background). “No, the person in the dark upper garment exited the lobby at 00:00:19 [c21], and the person in the dark graphic t-shirt entered the lobby area at 00:02:32 [c3].” | 3.8 s |
| `mohamed-elgheith-006` | Q6, fr, answerable, value `no` | No: person in black hoodie leaves the rear glass corridor and crosses to lower-left foreground 22:02:08–22:02:20 without visiting reception | `ANSWERED` (right verdict word, wrong reason/evidence) | `c1`: 16.0–26.0 s (`23:00:16Z`–`23:00:26Z`, earlier person walking towards doorway). “Non, la personne ne portait pas de sweat à capuche et ne s'est pas dirigée vers le comptoir de la réception avant de sortir [c1].” | 4.9 s |
| `mohamed-elgheith-007` | Q3, en, answerable | Summary of four people, two entering from lower-left and leaving behind glass wall, long empty middle, two coming from rear corridor to lower-left, ending empty | `EVIDENCE_ONLY` (`INVALID_ANSWER`) | No cited answer; one full-clip summary in other evidence; stream had `reset` version 2. “I could not write a reliable answer. Here are the clips that were found.” | 3.9 s |
| `mohamed-elgheith-008` | Q1, ar, unanswerable | Nobody carries a red backpack | `NOT_FOUND` | No citation; 20 other-evidence clips. “لم يتم العثور على أدلة مطابقة في الفترة المفهرسة.” | 6.0 s |
| `mohamed-elgheith-009` | Q4, ar, unanswerable | Nobody pushes a trolley | `NOT_FOUND` | No citation; 20 other-evidence clips. “لم يتم العثور على أدلة مطابقة في الفترة المفهرسة.” | 3.3 s |
| `mohamed-elgheith-010` | Q6, ar, answerable, value `yes` | Yes: person emerges from rear glass corridor after long empty period, 22:02:08–22:02:12 | `ANSWERED` (yes, citation mismatch) | `c1`: 152.0–162.0 s (`23:02:32Z`–`23:02:42Z`, caption describes a person entering from the rear background). “نعم، ظهر شخص من الخلف بعد فترة من خلو البهو في الكاميرا HallWide [c1].” | 2.9 s |

## Observations

- **Unanswerable abstentions:** both unanswerable questions returned `NOT_FOUND`.
- **Planning:** the French Q2 was rejected with `UNRESOLVED_TIME` before search although
  the API request supplied the full recording period. The English Q1 plan mapped
  “handheld device” to the `handbag` carried class; the Q4 plan used `EXIT`; several
  plans dropped clothing details such as the hoodie or the graphic T-shirt.
- **False negatives:** Q1 and Q4 returned `NOT_FOUND` even though `other_evidence`
  included relevant clips (for Q4, clips around 136–146 s and 160–170 s).
- **Wrong evidence:** Q1-fr cited the first 10 s (recording start) instead of the
  lower-left entry at 26–34 s; Q6-en cited a 152–162 s rear entry instead of the
  first entry at 26–34 s; Q6-fr cited a 16–26 s clip and denied the hoodie instead of
  citing the 128–140 s path; Q6-ar's yes answer cited 152–162 s rather than 128–132 s.
- **Summary failure:** the English Q3 ended `EVIDENCE_ONLY` with `INVALID_ANSWER` and a
  reset version 2; no checked summary reached the user.
- **Latency:** wall times were 1.2–8.9 s (answer `latency_ms` 858–6,662 ms where an
  answer was produced); no timeout or network error occurred.

## Limits

The labels are drafts from the Gemini description, not verified on the footage; the app
contains only capture 1 (`HallWide`), not the whole 8 min 54 s `citic-dev-hallwide`
camera-day; the questions have not been added to
`configs/evaluation/survqa/questions/mohamed-elgheith.csv` or reviewed; each question
was asked once; and free-text answers have no two-person judgement. Do not report this
pilot as an R17 metric.
