# SurvQA benchmark guide (R15)

Coordinator: Ons Alouini. All five members write and review questions. SurvQA checks the whole system: a question over a long recording, its true answer, and the moments that prove it.

Target (specification 9.1): 400 to 600 questions over 5 to 8 camera-days of 2 to 8 hours, at least 20 hours in total and at least 15 % unanswerable. That is about 80 to 120 questions and as many reviews per person.

**Current state: no question yet.** The files and tools are ready. The camera-days come from P05 (Gheith Mahmoud): each [built camera-day](Camera_Days.md) writes a `survqa.json` in the format below, to copy into `manifest.json` as it is. A test checks that this file loads without edits.

## Files

Everything is in [`configs/evaluation/survqa/`](../configs/evaluation/survqa/).

| File | Who edits it |
| --- | --- |
| `manifest.json` | Gheith Mahmoud adds the camera-days, from the `survqa.json` written by [P05](Camera_Days.md). Ons keeps the datasets and splits |
| `questions/<name>.csv` | Only you: the questions you write |
| `reviews/<name>.csv` | Only you: the questions you check |
| `resolutions.csv` | Two people together, after a disagreement |
| `test.lock.json` | Created by `freeze` |

Open the CSV files in a spreadsheet and save them as **CSV UTF-8**. Commas and semicolons both work. Never add videos, images or names of people.

A camera-day in `manifest.json`:

```json
{
  "id": "entrance-01", "camera": "entrance", "dataset": "ucf-crime",
  "timezone": "Africa/Tunis", "start": "2026-03-02T08:00:00", "end": "2026-03-02T12:00:00",
  "simulated_timeline": true, "sources": ["Normal_Videos_001", "Stealing_002"], "split": null
}
```

`sources` lists every original clip used, so that the same clip never appears in both splits.

`"development": true` marks development footage outside the specification target, such as the [CITIC-MTMC development camera-days](CITIC_Development_Footage.md). Such a day has no split. It serves the pilot and tuning only: `split` and `freeze` ignore it and its questions, `status` counts them apart, and they never reach the validation or test export. A development day must not share a source with a test day, and a question cannot mix development and benchmark days.

## 1. Write a question

Watch the footage first. A question from a template, a UCA sentence or a language model is only a draft: check its answer and times on the video.

| Column | What to write |
| --- | --- |
| `id` | Your name and three digits: `ons-001` |
| `camera_days` | One or more IDs, separated by spaces |
| `language` | `en`, `fr` or `ar` |
| `type` | See the next table |
| `difficulty` | `single_hop` (one moment is enough), `multi_hop` (combine several moments) or `long_range` (needs most of an hour or more) |
| `question` | As a user would ask it. Give the camera or period if the question is ambiguous without it |
| `answerable` | `yes` or `no` |
| `value` | Q2: the number. Q6: `yes` or `no`. Otherwise empty |
| `answer` | One short sentence, in the language of the question |
| `facts` | What a correct answer must say, separated by `\|`. Required for Q3 |
| `evidence` | `entrance-01 10:00:20-10:00:31; entrance-01 11:05:00-11:05:12`, in the camera-day's clock |
| `origin` | `manual`, `template` or `paraphrase` (language model) |
| `translation_of` | The ID of the original question, if this is a translation |
| `asked_at` | Optional local time (`2026-03-02T15:00:00`) for "this morning" or "in the last hour". Default: the end of the footage |

| Type | Example (invented) | Evidence to mark |
| --- | --- | --- |
| Q1 moment | When did a person with a red backpack enter? | The moment |
| Q2 count | How many cars entered between 14:00 and 16:00? | Every counted event |
| Q3 summary | Summarise 14:00 to 16:00 at the entrance. | The main moments |
| Q4 events | Find all moments when a vehicle stops at the gate. | **All** of them |
| Q5 cameras | Where did the person in white go after the hall? | Each sighting, in order |
| Q6 yes or no | Did the white van leave before noon? | The moment that proves it |

Rules:

- **An interval** starts when the action becomes visible and ends when it finishes. Do not add a margin.
- **Unanswerable** means that the footage shows nothing that answers the question. Make it plausible: a blue bag when only a red one appears, or the right event in the wrong period. "How many" with a true count of zero, and "did anyone" when nothing happened, are unanswerable, because the system answers "not found" there.
- **Q6 with "no"** still needs a moment that proves it, for example the van still parked at noon.
- Describe only clothes, objects and actions. Questions about identity, religion, ethnicity, health, age or gender are refused. They belong to the [R16 safety set](Retrieval_Evaluation.md#seed-case-files-v01).

## 2. Review

Ons runs `assign`. It adds each new question to the review file of the colleague with the fewest reviews, **without its answer**. Watch the footage and fill in the same label columns. Do not look at the author's file: the agreement would mean nothing.

A question is verified when both people agree on the answer and each interval overlaps its pair with IoU ≥ 0.5. Otherwise it waits for a resolution.

## 3. Resolve a disagreement

The author and the reviewer watch the clip together and add one row to `resolutions.csv`. **Do not change the first labels**: the published agreement must stay the real one.

- `decision`: `author`, `reviewer`, `new` (fill in the label columns) or `drop`.
- `same_answer`: required for Q3, because only a person can compare two summaries. For Q1, Q4 and Q5 it can say that the answers match although the times differ.
- `decided_by`: both names, separated by a space.

## 4. Split and freeze

`split` proposes which whole camera-days are for validation and test. It puts about 60 % of the questions in test, balances types, languages and unanswerable questions, and keeps together the days that share a source clip or a question. Ons copies the accepted result into `manifest.json`.

- **Validation**: calibration and tuning (R11, R05, R16).
- **Test**: final results only. Nobody tunes on it.

`freeze` requires every test question to be verified, the splits to be separate and the dataset terms to be approved. It records a fingerprint, the agreement and any specification target not met. After that, `check` fails if a test question or its camera-day changes.

## Commands

```sh
docker compose exec backend python -m recallcam_backend.query.evaluation.survqa check
```

| Command | Result |
| --- | --- |
| `check` | Every problem with its file and line. Run it before each commit |
| `status` | Progress, work left per person and targets not met |
| `assign` | Fills the review files |
| `agreement` | Same answers, Cohen's kappa on answerable or not, and interval IoU, before any resolution |
| `split` | Proposed splits |
| `freeze` | Fixes the test split |
| `export --split validation --output FILE` | Verified questions as JSON lines with absolute times. `test` works only after `freeze`; `development` gives the pilot questions, never reported as results. `--unreviewed` (development only) adds questions nobody reviewed yet, with their author's label and `"reviewed": false`, to try the system before the blind review. Each item also gives its `cameras` and camera-day `period` |

The test suite also checks the committed files, so an invalid row is found before a merge.

## Datasets and licences

Read at the source on 17 December 2026. `approved_by` is empty in the manifest until a team member accepts the terms; `freeze` requires it.

| Dataset | Licence found | Consequence |
| --- | --- | --- |
| [CITIC-MTMC](https://doi.org/10.5281/zenodo.17512043) | CC BY-NC-SA 4.0 | Non-commercial, with attribution. Shared adaptations keep the same licence |
| [UCA annotations](https://openaccess.thecvf.com/content/CVPR2024/supplemental/Yuan_Towards_Surveillance_Video-and-Language_CVPR_2024_supplemental.pdf) | Apache 2.0, "solely for academic and research purposes" | Keep the notices. Research use only |
| [UCF-Crime videos](https://www.crcv.ucf.edu/projects/real-world/) | None stated on the project page | Ask the authors or the supervisor. Do not redistribute |

Only text is committed: questions, answers and times, never footage. The same terms are recorded for P05 in [`configs/footage/manifest.json`](../configs/footage/manifest.json); keep the two lists in step.

## Choices to confirm with the team

- The author counts as the first of the "two students" who verify a question, so each one is watched by two people. Two reviewers besides the author would double the work.
- 60 % of the questions go to test. The specification gives no share.

## Streamed answers

SurvQA labels do not depend on how an answer is shown. With the [agreed SDK and streaming direction](Agent_Runtime_and_Streaming.md), R17 scores the **final checked outcome** stored by R13, never the text shown while it streams. A reset or an interrupted answer is a case for R17, not a new label.

## Status

**Partial**, 17 December 2026. The format, checks, review assignment, agreement, split, freeze and export pass `tests/test_survqa.py` with invented questions. No real question, camera-day or agreement figure exists.

18 December 2026. Merged with `main`: a camera-day written by the P05 tools loads in the SurvQA format (`tests/test_survqa.py`).

20 December 2026. Pilot started on four (now five) [CITIC-MTMC development camera-days](CITIC_Development_Footage.md) (8 min 54 s each, outside the footage target): Ali's 10 questions pass `check` and wait for `assign`.

20 December 2026. The four days are marked `development` (Ons): `split` and `freeze` ignore them, and `export --split development` gives their questions. Tested in `tests/test_survqa.py`.

22 December 2026. Ons adds 10 draft questions on a fifth development day, `citic-dev-hallseg` (the glass entrance doors): English, French and Arabic, all six types, two unanswerable. Ons checked every answer and time on the video (one clip per question, clock burned in). `check`: 20 valid questions, 0 problems. They wait for `assign` and a colleague's blind review.

22 December 2026. Gheith Mahmoud adds 10 draft questions on `citic-dev-pf` (the short passageway): 6 English, 4 French, types Q1-Q4 and Q6, two unanswerable. Times were read on 2-frame-per-second contact sheets of the built camera-day (about 0.5 s precision); each row's `note` says so until the author has checked it on the video. Capture 3 of *PF* shows the recording's own clock burned into the image (22:29:58 at the capture start), which differs from the camera-day clock (22:06:10): use the player time. `check`: 30 valid questions, 0 problems.

23 December 2026. The 10 `citic-dev-pf` questions are checked on the video: frame-to-frame motion at 12.5 frames per second and 2-frame-per-second sheets around every boundary (about 1 s precision). The draft had started each walk towards the camera at the side door; in fact each person first walks away to the far end, then turns. Five intervals moved by 6-11 s, questions 001, 002, 003 and 007 were reworded to remove that ambiguity; the counts and yes/no answers are unchanged. Ready for cross-review once Gheith Mahmoud has confirmed them.

23 December 2026. Boutheina adds 10 questions on `citic-dev-pc` (the long passageway towards the hall), the camera with no question of its own: 4 English, 4 French, 2 Arabic; types Q1-Q4 and Q6; two unanswerable (a trolley, a suitcase count of zero). Drafted from 1-frame-per-second contact sheets of the built camera-day, then every interval checked by the author on the video (start when the person first appears, end when they leave the frame). On this camera each capture shows both people walking towards the camera and out at the bottom, then coming back from the bottom and walking away; in capture 3 they walk towards the camera together (6 passages towards the camera in all). `check`: 40 valid questions, 0 problems. Ready for `assign` and a blind review.

25 December 2026. Gheith Mahmoud adds 10 draft questions on `citic-dev-showroom`, which had only three: 6 English, 3 French, 1 Arabic (a translation); types Q1-Q4 and Q6; one unanswerable (a white T-shirt). The day has six passages, alternately a person dressed all in black and a person in a dark T-shirt with a green print, each coming in and leaving by the back door; the last two overlap from 22:08:06 to 22:08:11. Times were read on 1-frame-per-second sheets, with 4 frames per second around the exits and the overlap (about 1 s precision), and match the CITIC ground-truth presence annotations. Each row's `note` asks Gheith Mahmoud to confirm. `check`: 50 valid questions, 0 problems.

25 December 2026. Gheith Mahmoud adds 10 draft questions on `citic-dev-hallwide` (the entrance hall), avoiding what Ali's nine already ask: 6 English, 3 French, 1 Arabic (a translation); types Q1-Q4 and Q6; one unanswerable (someone sitting on the sofas). They cover the crossings towards the passageway (six, counting each person; two together at 22:06:19-22:06:40) and each person's own crossings and returns. Times were read on 1-frame-per-second sheets (about 1 s precision) and match the CITIC ground-truth presence annotations. Each row's `note` asks Gheith Mahmoud to confirm. `check`: 60 valid questions, 0 problems.

25 December 2026. Gheith Mahmoud adds 5 multi-camera (Q5) questions that stay within one proposed split, as replacements for ali-004 and ons-008, which span both: four on test cameras (PC, PF, Showroom; one is a French translation) and one on validation cameras (HallWide, HallSeg). Every passage follows the route hall, long passageway (PC), far passageway (PF), back into PC, showroom, PC, hall. With the proposed splits applied (validation: HallSeg, HallWide; test: PC, PF, Showroom), `check` reports only ali-004 and ons-008. `check` on main: 65 valid questions, 0 problems.

25 December 2026. Gheith Mahmoud adds 10 draft questions on `citic-dev-pc` (the long passageway), avoiding what Boutheina's ten already ask: 6 English, 3 French, 1 Arabic (a translation); types Q1-Q4 and Q6; one unanswerable (a red jacket). They cover each person going through the door on the right near the far end (towards the showroom), coming out of it and walking to the far end (towards the hall), and who is in the passageway at a given time. Times were read on 1-frame-per-second sheets (about 1 s precision) and match the CITIC ground-truth presence annotations. Each row's `note` asks Gheith Mahmoud to confirm. `check`: 75 valid questions, 0 problems.

25 December 2026. Gheith Mahmoud adds 10 draft questions on `citic-dev-hallseg` (the glass entrance doors), avoiding what Ons's nine already ask: 6 English, 3 French, 1 Arabic (a translation); types Q1-Q4 and Q6; one unanswerable (a red cap). They cover the returns from the bottom right to the back right corner (six, three per person), the walk towards the camera together at 22:06 and the wait of the person in black at the back right from about 22:05:39 to 22:06:10. That wait is longer than the ground-truth presence annotation, which ends at 22:05:40; the rows' notes say so. Times were read on 1-frame-per-second sheets (about 1 s precision). Each row's `note` asks Gheith Mahmoud to confirm. `check`: 85 valid questions, 0 problems.

25 December 2026. Gheith Mahmoud adds 8 more multi-camera (Q5) questions that stay within one proposed split: four on validation cameras (HallSeg, HallWide: each person's first crossing, the crossing together at 22:06 and the last return of the person in the green-print T-shirt; one is in French) and four on test cameras (PC, PF, Showroom: two full routes of capture 2 and the route of the person in black in capture 3, with an Arabic translation). The validation split now has five Q5 questions without ali-004 and ons-008. With the proposed splits applied, `check` still reports only ali-004 and ons-008. `check` on main: 93 valid questions, 0 problems.

Next: the first camera-day from P05 (Gheith Mahmoud), then a pilot of about ten questions per person to test this guide. Scoring the system's answers belongs to R17: see [Answer evaluation](Answer_Evaluation.md). For R16, retrieval cases compare the camera since 26 December 2026: `survqa_retrieval` builds `RetrievalCase.camera_windows` from the evidence intervals, so a clip from another camera at the same time no longer counts as right. First results: [Retrieval evaluation](Retrieval_Evaluation.md#first-recall5-on-real-footage-26-december-2026).
