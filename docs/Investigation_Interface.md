# R12 conversation interface refinement

Mohamed Elgheith requested this frontend refinement. Mode: **Operate**, following the
installed Impeccable layout/craft guidance and existing forest/sage/Manrope system.
Base: main `6ffb6c3`, which includes the user-tested runtime wiring. Runtime behavior,
public answer/stream schemas, permissions and model responsibilities are unchanged.

## Layout and interaction

- The conversation uses the full workspace width until a completed selected answer
  contains cited or additional clips. Evidence and its grid remain unmounted during
  generation, on initial load, and for answers without clips. When evidence exists,
  the existing 320px/360px right column returns at xl/2xl. The evidence panel has natural
  content height, with no viewport height/minimum or forced inner scrolling; its size
  follows the player, selected description and cited list. Conversation height and
  scrolling stay independent. A new request selects the new turn and clears prior
  evidence selection, so errors/cancellation do not automatically restore stale clips.
- Search context is a shared Radix/shadcn modal, opened from the page header. Opening
  it never changes grid dimensions. Camera/period remain summarized above the chat.
  The modal contains camera and optional period only. Done, Escape, the close button
  and outside dismissal keep the current in-memory values. Controls remain frozen during response generation; this is not a Save API.
- Additional matches use the full page width **below both columns**: one column on
  phones, two at sm, three at xl, four at 2xl. Cards show recording previews, camera,
  date/time/timezone and full wrapping captions. Recording previews are explicitly
  labelled; no exact-moment thumbnail or person identity is inferred.
- The section explains that these candidates were retrieved during the investigation
  but not cited in the final answer. They need not come from the same recording or
  camera as cited evidence, and are not implicitly verified matches. The backend's
  citation/other-evidence classification, ordering and all results are preserved.
- Selecting any card uses the existing per-turn selection and private player; selecting
  it again replays it. The selected description is readable beneath the player, and
  feedback remains beside the player/cited clip. Long text wraps; no caption truncation
  is applied to the new additional/cited cards. Existing clickable answer times retain
  their camera-to-original offset mapping.
- Below xl, the conversation and evidence stack before the full-width additional grid.
  A collapsed **Explore timeline** disclosure below the grid preserves per-camera time
  navigation without dominating the narrow evidence column. A legend explains cited,
  additional and selected markers; uncited markers display a play icon instead of an
  empty box, with camera/date/time/timezone in their hover title.
- Live and saved questions use the same `InvestigationWorkspace` and
  `InvestigationConversation`: matching adaptive widths, scrollable conversation,
  natural-height evidence and full-width additional-match grids. History retains its read-only saved question,
  reason, metadata and authorized search steps. It does not ask the model again or
  expose a new-question composer. Deleted-recording guards remain enabled in both
  evidence sections. Permissions, playback, export and feedback endpoints are unchanged.
- The composer shows the question and, immediately below it, the required search
  reason in a compact labelled row. Send/Stop, Enter, Shift+Enter and IME handling
  retain their existing behavior. The 3–300-character reason is visible without
  opening the context modal and remains frozen while a response is running.
- The reason remains required and is attached to every backend question. Values persist
  in this page's memory for subsequent questions. They are not browser-persisted or
  server conversation memory. Controls are frozen while a response is in progress.
- A missing/short reason displays an inline error and focuses the visible reason
  input, alongside the top-right toast; it does not open the modal. Camera/period
  errors open the modal, mark and focus the affected control after mount, and show
  its inline alert. Backend reason validation and per-question audit are unchanged. Period conversion retains DST ambiguity handling and
  requires one camera timezone. Switching to a different timezone clears the dates.
- Each turn snapshots its context in memory. Editing/retrying a question restores its
  prior controls. An account change cancels the old stream and clears conversation/context.
- Conversation scrolling follows new output while near the bottom. Scrolling up leaves
  the reader in place, with a Latest response button. The composer remains outside the
  scrolling message area. New investigation clears the local conversation, not saved history.
- Citations, evidence selection, review buttons, Stop, RTL text, sample labelling and
  private playback keep their existing paths. No new model calls are made by this layout.

The presentation is conversational, but **each question remains independent** as defined
by R08/R13. Do not imply that prior messages are sent to the model or add authentication
sessions/context compaction as part of this visual change.

## Collapsible response activity

Each turn can expand an Activity disclosure populated by actual public stream events:
planning/searching/writing/correction phases, tool start/completion/failure/stopping,
returned clip counts and draft resets. Final outcomes are identified separately. Tool
function names are shown alongside their localized labels so the request's direction is
understandable. Earlier start events do not remain animated after their call has ended.

This is an activity log, not private model reasoning. System prompts, hidden chain of
thought, raw tool arguments/results and credentials are not added to the public stream.
Users with `audit:read` can follow the stored audit link for a completed answer; the
existing server still decides which audit details they may read. The new ordered
activity list is transient UI state; persisted history retains its existing audit format.

## Verification

The user authorized integrating this interface for team testing on the consolidated release. The original branch received source formatting only. Consolidated local-gate results are recorded in [Team testing](Team_Testing.md); no real model calls or browser review were added by this UI cleanup. Source formatting only. Impeccable's context engine was unavailable earlier
in this session; the documented local-context fallback and relevant references were used.
No rendered review or engine scan is claimed. It is now integrated with the runtime and manual model health; rendered acceptance is still pending.

Manual checks: desktop/mobile layout; modal validation/focus/close and focus return; camera/date/DST
rules; required purpose reused per question; Enter/Shift+Enter/IME; live text and Activity
while tools run; Stop/error/reset states; scrolling up during generation; citations and
evidence; sample mode; history and audit permissions. Run the normal local gate before
claiming automated verification.

## Clickable answer timestamps

Clock times in final answers now seek within the cited recording in chat and history.
Camera timezones and original-recording offsets determine playback positions. Ambiguous
sources/dates open a source chooser; unsupported times remain plain text. Numeric
citations remain available. This changes navigation, not timestamp accuracy.

Ten focused Node tests passed. Full local gate passed; Mohamed Elgheith confirmed the timestamp navigation works and authorized merge.
Chrome rendered the controls, but private playback reported backend unavailability.
The earlier Chrome playback check encountered backend unavailability; the later successful user test completes this scoped acceptance. No backend contract or model behaviour changed.

## Evidence workspace refinement

Implemented on `feat/r12-investigation-evidence-layout` from main `3af3973`, following
Mohamed Elgheith's full-width additional-grid direction. Impeccable's Operate/layout
references guide the existing forest/sage/Manrope design; no new dependency, image,
backend contract, environment key or model request is introduced. TypeScript and all
10 timestamp/navigation tests passed. The full `python scripts/check.py` gate passed:
1,392 Python tests passed, 3 skipped; 10 frontend tests, lint/format, all 37 frozen
contracts, migrations/schema drift, container/service/storage checks, frontend
production build and disposable cleanup passed. Documentation links and Impeccable
layout detection passed. Main remained at `3af3973` before merge. No graphical/browser
checks or real provider calls are performed; rendered review remains with the user.

## Visible reason and matching saved-question layout

Follow-up on `feat/r12-composer-reason-history`, based on main `39f45fd`:
Mohamed Elgheith requested that the required reason stay below the question, outside
the camera/period modal, and that saved-question evidence use the same split layout.
Both routes now reuse the workspace geometry and evidence/grid components. Existing
history authorization, deletion behavior and feedback/export API calls are preserved.
No environment, migration, model or backend contract change is needed. TypeScript and
all 10 timestamp tests passed. The full `python scripts/check.py` gate passed:
1,392 Python tests passed, 3 skipped, 10 frontend tests, lint/format, frozen
contracts, migrations/schema drift, container/service/storage checks, production
build and disposable cleanup. Changed documentation links and Impeccable layout
detection passed. Main remained at `39f45fd` before merge. User visual review remains
pending; no graphical browser, real provider or developer-database checks were run.

## Evidence-aware width and content height

Follow-up on `feat/r12-adaptive-evidence-layout`, based on main `ba80fc8`:
`InvestigationWorkspace` accepts an optional evidence pane and reserves the right column
only when that pane exists. Live chat requires a completed selected answer with at least
one clip and no running request; history applies the same clip requirement. Additional
matches and the timeline share this visibility gate. Empty/failed/stopped/no-evidence
responses remain readable in the full-width conversation. Viewing a previous completed
answer can show its clips again after generation ends. The reason field, context modal,
playback callbacks, exports and deleted-recording guards are retained. No backend,
environment, provider call or schema change is needed. TypeScript and all 10 existing
timestamp regressions passed. Full `python scripts/check.py` passed: 1,392 Python
tests passed, 3 skipped, 10 frontend tests, lint/format, frozen contracts, migration
and schema checks, container/service/storage checks, frontend production build and
disposable cleanup. Documentation links and Impeccable layout detection passed; main
remained at `ba80fc8` before merge. No graphical/browser review was
performed; user visual acceptance remains pending.

## Browser speech dictation

The live investigation composer includes a microphone button beside Send. Dictation is
client-side only: `@huggingface/transformers` runs Whisper in a dedicated Web Worker
through `automatic-speech-recognition`, using `onnx-community/whisper-base` by default
and `Xenova/whisper-tiny` as the lightweight fallback. Quantized weights are preferred
(q4 on WebGPU, q8 on WASM), with automatic WebGPU to WASM CPU fallback and base to tiny
fallback. Models load lazily on first use and are reused for the page lifetime; browser
Cache storage keeps downloaded weights locally across visits. The model is
multilingual; a compact language selector beside the microphone passes English (`en`),
French (`fr`) or Arabic (`ar`) to Whisper for each chunk (English by default).

Microphone capture uses the browser audio APIs and converts audio to mono 16 kHz PCM.
A pure streaming resampler and an energy gate skip silent chunks. Rolling 4-second
audio chunks (1-second overlap) run one inference at a time; Whisper tokens stream into
a temporary live-transcript preview above the composer as they are generated, with
shared overlap words removed from the preview and from the final addition. When a chunk
finishes, its merged text is appended to the existing question draft without replacing
it, remains editable, and is sent to the investigation API only when the user submits.
The button and composer footer expose permission, model loading/download progress,
recording (with a compact animated voice waveform instead of a listening prompt),
token streaming, final transcription and error states. Stopping releases microphone tracks
and audio resources; starting a new response is blocked while dictation is active.
Existing text, reason, camera/period context, Enter/Shift+Enter/IME behavior, Stop and
sample mode are unchanged.

Audio is never uploaded, stored on the server, or persisted in browser storage. No
backend endpoint, worker, container, pipeline or database change is involved; only
accepted question text reaches the existing chat API. Browsers without microphone,
AudioWorklet or Worker support receive an inline explanation, and denied permissions
or model/inference failures leave any existing draft intact for manual retry.

Typed unit tests cover PCM resampling and silence detection, overlap transcript
deduplication (including English, French and Arabic), streamed preview/final-commit
handling, draft appending, sequential chunk scheduling, model/device fallback order and
error messages. Frontend production build and the full repository gate verification are
recorded in [Team testing](Team_Testing.md) when run; rendered microphone/model-download
acceptance in a real browser remains manual.
