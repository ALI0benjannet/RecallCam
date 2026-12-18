# Question history, feedback and evidence export (R13)

Owner: Ons Alouini. Every question from the [investigation chat](Investigation_Chat.md) is stored with its user, time, reason, result and returned clips (P5). Users can reopen their questions and review the answers. Supervisors can audit every question and export evidence.

## What is recorded

| Table | Content |
| --- | --- |
| `queries` | User, time, reason, question, chosen limits, plan, result, confidence, model, prompt version and latency |
| `query_clips` | Every clip returned, cited or not: recording, camera, index revision, times and the R08 citation |
| `query_tool_calls` | The agent's tool calls: arguments, outcome, evidence IDs, count and latency |
| `query_feedback` | One verdict (`correct` or `wrong`) per user on the answer or on a clip |

Migration `0009_query_history` creates them. It follows the P15 catalogue migration (`0008_publication_catalogue`).

1. The question is committed as `RUNNING` **before** the search. If the database is unavailable, nothing is searched.
2. The result and its clips are committed **before** they are sent. If that fails, the user gets an error and no clip.
3. Refused and failed questions are recorded too. Internal errors are not copied into the record.
4. A question finishes and is recorded even if the user presses Stop. A backend crash leaves it `RUNNING` ("Unfinished").

The reason is required, with 3 to 300 characters. The system does not judge whether it is valid; the supervisor does.

## Who can do what

| Action | Operator | Supervisor, administrator |
| --- | --- | --- |
| See own questions, give feedback | Yes | Yes |
| See everyone's questions and the search steps | No | Yes (`audit:read`) |
| Export evidence | No | Yes (`evidence:export`) |

Another user's question returns 404 to an operator, as if it did not exist. Playback still goes through the recording's own authorization.

## API

| Route | Purpose |
| --- | --- |
| `GET /api/queries?scope=mine\|everyone&search=&page=` | Paginated history. `everyone` needs `audit:read` |
| `GET /api/queries/{id}` | The stored result, in the same shape as the last line of the live stream |
| `PUT /api/queries/{id}/feedback` | `{"target": "answer" or "c1", "verdict": "correct", "wrong" or null}`. `null` withdraws it |
| `POST /api/queries/{id}/export` | ZIP file. `{"clip_ids": [...]}` is optional; the default is the cited clips |

The request models are in `recallcam_shared.contracts.history`.

## Evidence export

The ZIP contains one MP4 per clip and `report.json`: the question, reason, user, answer, exact times, camera, the SHA-256 of each clip and the SHA-256 of the original recording when it is known. Clips are cut from the original and re-encoded so that they start and end at the cited times; the report says they are copies.

Limits: 20 clips, 15 minutes of video in total, 10 minutes of processing, one export at a time per backend process. Originals are copied to private scratch storage under `data/exports` and removed afterwards; a backend crash can leave a folder there. Each export is added to the audit log as `query.evidence_exported`.

The ZIP is not signed. Once downloaded, RecallCam can no longer delete it.

## Deleted recordings

Manual and automatic deletion share the same path. It erases the answer text, the counts and the clip descriptions of every answer that returned the recording, including an answer that also used other recordings. The question, its reason, the user, the search arguments and the returned clip IDs and times stay, because P5 requires that audit. If a recording is deleted while a question is running, the user gets an error and no clip.

There is no automatic deletion of the history itself. How long to keep it is a team decision.

## Feedback for evaluation

`query_feedback` joined with `query_clips` gives the question, the clip, its rank and the verdict. R15 and re-ranker tuning can read it; nothing is trained automatically.

## Streaming extension (pending)

The [agreed SDK and streaming direction](Agent_Runtime_and_Streaming.md) does not change what is stored: only the **final checked outcome** is saved as the answer, never a partial draft. Once R08/R12 stream checked segments and tool cards, R13 will also store each tool card's final state (started, finished, failed, cancelled) and mark an interrupted question as cancelled instead of `RUNNING`. The existing `query_tool_calls` table already keeps the arguments for the audit; tool cards on the screen never show them.

## Status

**Partial**, 17 December 2026. Passed: the test suite with a temporary PostgreSQL 16 (migration up, down and up again, model check), FFmpeg cutting on a generated video, and a browser check at 1440 px and 375 px with the real API, a temporary database and scripted models. The check covered the reason, feedback, history, search steps, an exported ZIP, a refusal, an Arabic question, an operator refused on export and audit, and a deleted recording.

Not tested: a real model, a real index, real footage and real object storage. Questions stay unavailable until P15 and `LLM_MODEL_ID` are ready, so the history is empty until then. The answer contract (R08, draft 0.1) still needs the R01 agreement.
