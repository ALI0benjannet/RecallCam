# Question history, feedback and evidence export (R13)

Owner: Ons Alouini. Every question from the [investigation chat](Investigation_Chat.md) is stored with its user, time, reason, result and returned clips (P5). Users can reopen their questions and review the answers. Supervisors can audit every question and export evidence.

## What is recorded

| Table | Content |
| --- | --- |
| `queries` | User, time, reason, question, chosen limits, plan, result, confidence, the counted number of a Q2 answer (`answer_count`), model, prompt version and latency |
| `query_clips` | Every clip returned, cited or not: recording, camera, index revision, times and the R08 citation |
| `query_tool_calls` | The agent's tool calls: arguments, outcome, evidence IDs, count and latency |
| `query_feedback` | One verdict (`correct` or `wrong`) per user on the answer or on a clip |

Migration `0010_query_history` creates them. It follows the P09 migration (`0009_tracks_and_events`). Migration `0011_cancelled_questions` adds the `CANCELLED` status and `answer_count` (R01 1.0); going back turns `CANCELLED` rows into `ERROR`.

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

## Streamed answers

With [streaming](Investigation_Chat.md#stream), only the **final checked outcome** is saved as the answer, never the streamed text. A question stopped by its user, or whose browser left, is saved as `CANCELLED` ("Stopped" on the page) with its message and the tool calls that ran; its streamed text is not kept. Each tool call row keeps its outcome (`OK`, `NO_MATCH`, `FAILED`, ...), which is the final state of its card; the card label is derived from the tool name. Cards never show arguments; supervisors see them in the audit.

## Status

**Partial**, 17 December 2026. Passed: the test suite with a temporary PostgreSQL 16 (migration up, down and up again, model check), FFmpeg cutting on a generated video, and a browser check at 1440 px and 375 px with the real API, a temporary database and scripted models. The check covered the reason, feedback, history, search steps, an exported ZIP, a refusal, an Arabic question, an operator refused on export and audit, and a deleted recording.

19 December 2026 · Migration `0011` passed up, down, up and the model check on PostgreSQL 16; a [stopped question](../tests/test_query_history.py) is stored as `CANCELLED` with its tool calls, and a Q2 count is read back unchanged. Full suite: 761 passed, 33 skipped.

Not tested: a real model, a real index, real footage and real object storage. Questions stay unavailable until P15 and `LLM_MODEL_ID` are ready, so the history is empty until then. The stream events (draft 0.1) still need Boutheina's agreement (R01).

## Shared investigation layout

Saved-question details use the same [investigation workspace](Investigation_Interface.md#visible-reason-and-matching-saved-question-layout)
as live chat: the wide question/answer column, right-hand player and cited evidence,
and full-width additional-match grid below both. The saved reason remains read-only
in question metadata. Stored citation timestamps and grid selections reuse the same
player and callbacks; no new model request is made. Deleted-recording guards, role
checks, feedback and export remain unchanged. TypeScript and existing timestamp
regressions passed; full local validation and user visual acceptance are tracked in
the interface guide.
