# R12 investigation chat (partial)

Owner: Ons (R12). The `/chat` page sends a question, shows the progress, then displays one checked answer with clips that the player can jump to.

## Agreed streaming extension

18 December 2026: [Agent runtime and streaming](Agent_Runtime_and_Streaming.md)
defines the agreed target: OpenAI Agents SDK orchestration in R08, progressively
streamed checked answer text, tool activity bubbles/cards and a working indicator.
Extend this existing chat with Ons's R08/R09/R11 changes and coordinate the stream
contract with Boutheina (R01). **This extension is not implemented yet.** The route,
events and checks below describe current behavior.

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

The answer is a stream of JSON lines (`application/x-ndjson`):

1. `{"type": "progress", "step": …}` with `planning`, `searching`, `writing`, `looking_closer` or `correcting`.
2. One final line: `answer` (with names, timezone and private thumbnail of each recording), `rejection` or `error`. Each carries the `query_id` of the [stored question](Query_History.md); the outcome is saved before it is sent.

**Current behavior:** draft text is never streamed; the answer appears after full R11
validation. The agreed extension buffers/checks small meaningful answer segments and
streams accepted text before generation finishes, followed by final validation and
reset/replacement if needed. See the [evidence-preserving streaming rules](Agent_Runtime_and_Streaming.md#stream-text-while-preserving-evidence-checks).
Raw tool arguments and private reasoning remain on the server.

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
- **Current Stop:** stops waiting; the server can continue the question. The agreed
  extension must cancel request-owned SDK work, prevent later calls and clean up;
  upstream inference cancellation remains provider-dependent.

## To connect it to live data

Set `app.state.investigator` in [`main.py`](../backend/src/recallcam_backend/main.py) to an `Investigator`. It needs:

| Input | From |
| --- | --- |
| Published revisions (`catalogue`) | P15, Mohamed Elgheith |
| Search (`ranker`) | P08/P09 (Ali), P10/P13 (Gheith Mahmoud) |
| Captions and clip inspection | P11 and R10, Mohamed Elgheith |
| Served language model | `LLM_MODEL_ID` |

## Status

- 17 December 2026 · [R12 tests](../tests/test_investigation.py) passed with synthetic evidence and scripted models.
- 17 December 2026 · Typecheck and production build passed. The page was used in a browser (1440 px and 375 px) against the real API with a temporary PostgreSQL database, scripted models and a generated test video: progress, citation jumps, timeline, period, Arabic, refusal, model failure, stop, unavailable state and sample.
- No real model, index, surveillance footage or object storage was used.
- One camera or all cameras can be chosen. The API accepts a list.
- Each question is independent and needs a reason. The page is cleared when it is left; past questions are in the [question history](Query_History.md).
