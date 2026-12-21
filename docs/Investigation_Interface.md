# R12 conversation interface refinement

Mohamed Elgheith requested this frontend refinement. Mode: **Operate**, following the
installed Impeccable layout/craft guidance and existing forest/sage/Manrope system.
Base: main `6ffb6c3`, which includes the user-tested runtime wiring. Runtime behavior,
public answer/stream schemas, permissions and model responsibilities are unchanged.

## Layout and interaction

- The conversation is the primary, wider column. Camera, optional period and required
  search purpose are separate shared controls above the evidence panel on the right.
- Below 1280px the context panel precedes the conversation and starts collapsed;
  evidence follows the conversation. On desktop the context starts expanded. Its
  button remains keyboard accessible and announces its expanded state.
- The message composer contains only the question, Send and Stop. Enter sends,
  Shift+Enter inserts a line, and IME composition never triggers submission.
- The reason remains required and is attached to every backend question. Values persist
  in this page's memory for subsequent questions. They are not browser-persisted or
  server conversation memory. Controls are frozen while a response is in progress.
- A validation error opens the context and focuses the affected control, with the
  existing top-right toast. Period conversion retains DST ambiguity handling and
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

Manual checks: desktop/mobile layout; collapsed-context validation/focus; camera/date/DST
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
