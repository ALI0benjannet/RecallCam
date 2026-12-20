# R12 investigation chat (partial)

Owner: Ons (R12). The `/chat` page sends a question, shows the progress, then displays one checked answer with clips that the player can jump to.

## Streaming

19 December 2026: the chat follows [Agent runtime and streaming](Agent_Runtime_and_Streaming.md).
While the agent works, the page shows a card for each lookup, then the answer
sentence by sentence as R11 accepts it, then the final checked answer. The stream
events are a **draft (0.1) still to be agreed with Boutheina (R01)**.

**Today the page says that questions are unavailable.** No index is published, so nothing live can be searched. A clearly labelled sample shows the page with invented records.

| Part | Code |
| --- | --- |
| Question workflow | [`query/investigation.py`](../backend/src/recallcam_backend/query/investigation.py) |
| API | [`routes/queries.py`](../backend/src/recallcam_backend/routes/queries.py) |
| Page | [`app/chat/page.tsx`](../front/src/app/chat/page.tsx) and [`components/investigation/`](../front/src/components/investigation/) |
| Stream client and types | [`lib/investigation.ts`](../front/src/lib/investigation.ts) |
| Labelled sample | [`lib/sample-investigation.json`](../front/src/lib/sample-investigation.json), checked against the R08 contract by the tests |

## API

Both routes need `queries:create`.

| Route | Result |
| --- | --- |
| `GET /api/queries/status` | `{available, message}` |
| `POST /api/queries` | Body: `question`, `purpose` (the reason for the search, 3 to 300 characters, required by [R13](Query_History.md)), and optionally `camera_ids`, `t_start_abs` and `t_end_abs` (with a UTC offset, both or neither). HTTP 501 while the workflow is unavailable |

### Stream

The answer is a stream of JSON lines (`application/x-ndjson`), defined in
[`contracts/stream.py`](../shared/src/recallcam_shared/contracts/stream.py). Every
line has `stream_version` (`"1.0"`, agreed with Boutheina (R01) on 19 Dec 2026), the
`query_id` of the [stored question](Query_History.md) and `seq`, which starts at 0 and goes
up by one for each line. `stream_version` is separate from the 1.0 data contracts: it follows
the interface and may change more often.

| `type` | Fields | Meaning |
| --- | --- | --- |
| `progress` | `step`, `language` | `step` is one of `planning`, `searching`, `writing`, `looking_closer`, `correcting`. `language` (`en`, `fr`, `ar`) comes with `searching`, once the question is understood |
| `tool` | `call_id`, `tool`, `state`, `found` | One lookup: `running`, then `completed`, `failed` or `cancelled`. `tool` is a stable key (`search`, `events`, `summary`, `moment`, `inspect`, `other`) that the page shows in the question's language. `found` (clips returned, possibly 0) is given only when `completed`. Never the arguments or results |
| `text` | `version`, `delta`, `citations` | Checked text to add to answer `version`. `citations` are exactly the markers in `delta`, written `c1`, `c2`, … once each |
| `reset` | `version` | Earlier text is withdrawn (the model called a tool or had to correct itself); later text belongs to this version, which is the previous one plus 1 |
| `answer` | `answer`, `recordings` | Final. `answer` is the Answer 1.0 without the tool-call audit trace; `recordings` gives each recording's `title`, `camera_name`, `timezone` and `thumbnail_url` |
| `rejection` | `rejection` | Final. A `QueryRejection` 1.0 |
| `error` | `code`, `message` | Final. `code` is an `AnswerFailure` (`LLM_UNAVAILABLE`, `LLM_ERROR`, …), a `QueryErrorCode` or `EVIDENCE_DELETED` / `INTERNAL_ERROR`, so the page can react without reading `message` |
| `cancelled` | `message` | Final. The question was stopped |

Exactly one final line, and it comes last. The outcome is saved before it is sent. A line
that does not match the contract is never sent: the server drops it, or ends with an
`INTERNAL_ERROR` if it was the final line. `validate_stream(events)` in the contract checks a
whole stream (seq from 0 without a gap, one `query_id`, one final line last, text of the
current version, tool cards that end once); the
[example stream](../tests/contracts/fixtures/stream.jsonl) passes it.

**When text is shown.** The model's words are kept on the server until a sentence ends (the last one when the model finishes its message).
The sentence is sent only if [R11](Grounded_Answers.md) accepts it: it cites clips
that exist, its numbers and times match the evidence, and it is in the question's
language. A sentence that fails waits for more text and is never shown. Text written
before a tool call is withdrawn with `reset`. The full answer is still checked at the
end, and the final `answer` line replaces the streamed text.

**Client.** The page ignores lines from another question, repeated or late lines, and
anything after the final line. It reads lines split across network chunks.

## Limits chosen by the user

- The planner only sees the chosen cameras, so it cannot pick another one.
- The period and the time in the question are combined. With 12 December selected, "between 14:00 and 16:00" means that day.
- If they do not overlap, the question is refused with an explanation. It is not reported as an absence.
- No published recording in the chosen scope gives `INDEX_UNAVAILABLE`, not "nothing found".

## Page behaviour

- A citation, an evidence card and a timeline marker all do the same thing: start the recording at the beginning of the clip. Another clip of the same recording reuses the open player.
- Playback uses the existing private link route, so access is checked again for every recording.
- Solid markers are cited. Dashed markers were found but not cited. A long period can be shown whole or zoomed to the clips.
- Thumbnails show the recording, not the exact moment. The page says so. Without a thumbnail, an icon is shown.
- The period uses the camera's timezone. If cameras have different timezones, choose one camera first.
- Arabic questions and answers are shown right to left.
- **Stop** closes the stream. The server notices within half a second, stops the SDK
  run, starts no other tool or model call, and saves the question as `CANCELLED` with
  the tools that ran. Streamed text stays on the page, marked "Incomplete answer". A
  request already sent to the model server may still finish there; that depends on the
  server.
- Each lookup shows a small card: a spinner while it runs, then a tick with the number
  of clips ("no match" for 0), a cross if it failed, or a dash if stopped.

## To connect it to live data

Set `app.state.investigator` in [`main.py`](../backend/src/recallcam_backend/main.py) to an `Investigator`. It needs:

| Input | From |
| --- | --- |
| Published revisions (`catalogue`) | P15, Mohamed Elgheith |
| Search (`ranker`) | P08/P09 (Ali), P10/P13 (Gheith Mahmoud) |
| Captions and clip inspection | P11 and R10, Mohamed Elgheith |
| Served language model | `LLM_MODEL_ID`, with `agent=AnswerAgent(model, model_settings=settings)` where `model, settings = answer_model(app_settings)` |

## Status

- 17 December 2026 · [R12 tests](../tests/test_investigation.py) passed with synthetic evidence and scripted models.
- 17 December 2026 · Typecheck and production build passed. The page was used in a browser (1440 px and 375 px) against the real API with a temporary PostgreSQL database, scripted models and a generated test video: progress, citation jumps, timeline, period, Arabic, refusal, model failure, stop, unavailable state and sample.
- 19 December 2026 · [Streaming tests](../tests/test_answer_streaming.py): the first checked sentence reaches the client while the model is still writing (the scripted model is held back), wrong sentences are never sent, a correction resets the text, tool cards follow several calls with no-match and failure, Stop prevents later calls, and leaving the page cancels the run and saves it. Typecheck and production build passed.
- 19 December 2026 · Browser check against the real API, a temporary PostgreSQL database and a scripted model that writes word by word: tool card, text appearing sentence by sentence, final answer with playable citations, and Stop with "Incomplete answer".
- No real model, index, surveillance footage or object storage was used.
- One camera or all cameras can be chosen. The API accepts a list.
- Each question is independent and needs a reason. The page is cleared when it is left; past questions are in the [question history](Query_History.md).
