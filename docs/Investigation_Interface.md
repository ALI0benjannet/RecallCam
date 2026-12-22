# R12 conversation interface refinement

Mohamed Elgheith requested this frontend refinement. Mode: **Operate**, following the
installed Impeccable layout/craft guidance and existing forest/sage/Manrope system.
Base: main `6ffb6c3`, which includes the user-tested runtime wiring. Runtime behavior,
public answer/stream schemas, permissions and model responsibilities are unchanged.

## Layout and interaction

- The conversation keeps the existing wide column (320px evidence column at xl,
  360px at 2xl). The player and cited evidence occupy the right column at the same
  desktop height; cited descriptions scroll inside it instead of extending an empty
  page alongside the conversation.
- Search context is a shared Radix/shadcn modal, opened from the page header. Opening
  it never changes grid dimensions. Camera/period remain summarized above the chat.
  Done, Escape, the close button and outside dismissal keep the current in-memory
  values. Controls remain frozen during response generation; this is not a Save API.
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
- History continues to use the shared combined evidence view; only chat opts into the
  split viewer/grid. Shared marker accessibility and card selection styling also apply
  to history. Permissions, private playback, export and feedback endpoints are unchanged.
- The message composer contains only the question, Send and Stop. Enter sends,
  Shift+Enter inserts a line, and IME composition never triggers submission.
- The reason remains required and is attached to every backend question. Values persist
  in this page's memory for subsequent questions. They are not browser-persisted or
  server conversation memory. Controls are frozen while a response is in progress.
- A validation error opens the modal, shows an inline alert, marks the affected control
  invalid and focuses it after dialog mount, alongside the existing top-right toast. Period conversion retains DST ambiguity handling and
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
