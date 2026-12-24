# P12 hierarchical summaries (partial)

Owner: Ons (P12). Inputs: P06 final chunks (Gheith Mahmoud), P08/P09 tracks, events and selections (Ali), P11 captions (Mohamed Elgheith). Output: the P01 [`Summary`](../shared/src/recallcam_shared/contracts/summaries.py) for P13 indexing and the `get_summary` tool.

| Part | Code |
| --- | --- |
| Periods, prompt input and checks | [`summarization.py`](../worker/src/recallcam_worker/summarization.py) |
| Checkpointed stage | [`stages/summaries.py`](../worker/src/recallcam_worker/stages/summaries.py) |
| Table and access | [migration 0007](../migrations/versions/0007_summaries.py), [`database/summaries.py`](../shared/src/recallcam_shared/database/summaries.py) |
| Prompt | [`summary.v0.1`](../configs/prompts/summary.v0.1.md) |

## How it works

1. **Periods.** Ten minutes, hours and days follow the camera's local clock, so "14:00 to 16:00" matches whole summaries. The first and last periods are cut to the recording.
2. **No repetition.** An overlapping chunk belongs to the period holding its midpoint, an event to the one holding its start.
3. **Levels.** Ten-minute summaries use captions and events. Hours use ten-minute summaries and days use hours. Each keeps its child chunks, events and child summaries. Event counts are computed by code at every level.
4. **Quiet periods.** A static period gets a fixed sentence without an LLM call. It says no scene change was detected, never that nothing happened.
5. **Single part.** An hour or day with one child repeats its text without another call.
6. **Long timelines.** A timeline over 24,000 characters is summarized in parts, then combined.

## Checks on the generated text

Every clock time and digit in the text must appear in the data sent to the LLM. An invalid text gets one correction. If it fails again, the summary becomes a plain list of the recorded facts, marked with the model `rule:timeline-list`. A wrong fact that uses valid values, or a number written in words, is not detected.

A missing caption on an active chunk stops the stage. So does an unavailable LLM; a retry resumes after the last saved summary. The prompt version and model must match those captured by the job.

## Connecting the stage

The [production runtime](Full_Processing_Pipeline.md) registers `configured_summary_stage`. `StoredSummarySource` reads committed P06/P08/P09/P11 outputs, validates exact caption/static coverage and supplies `Video.recording_timezone`, also used by P14 (`Africa/Tunis` in the local deployment). Its HTTP LLM client uses captured settings and same-model router failover; writes use `FencedStorage`. Resume validates stored summary IDs and the last manifest. Deleting a recording removes its summaries and manifests; P15 cleanup removes retired revision outputs. This adapter is implemented but not yet exercised with real data or the local gate.

The job must capture `summary.v0.1` as the LLM prompt version.

The [R08 move to the OpenAI Agents SDK](Agent_Runtime_and_Streaming.md) concerns the online agent only. P12 keeps the shared `HttpLLMClient` and its `chat` calls; it does not stream, because summaries are written in the worker and nobody watches them being produced.

## Status

- 17 December 2026 · [P12 tests](../tests/test_summaries.py) passed (26 tests) with synthetic records and a scripted LLM. The full suite passed on a temporary PostgreSQL 16 database (373 passed, 2 Redis cases skipped), including stage resume and deletion. Migration 0007 upgraded, rolled back and upgraded again; Alembic found no schema drift. Ruff and Black passed for the new files.
- No real LLM, caption or footage was used. Summary quality and cost are not measured.
- 22 December 2026 · on Gemini (`gemini-3.5-flash-lite`, free tier, through `HttpLLMClient`): a 30-minute invented recording (9 captions, 3 entries and 1 exit, the rest static) gave three 10-minute summaries and one hour summary, all written by the model and accepted by `unsupported` on the first try (4 calls, 34 s, no plain-list fallback). Counts and clock times matched the source; the day summary reused the single hour, as designed. Summaries use plain text, not JSON mode. No footage was used.
- 23 December 2026 · first summary of a real recording, development footage only ([HallSeg](CITIC_Development_Footage.md), 8 min 54 s, 67 captions): one ten-minute summary by `gemini-3.5-flash-lite`, reused word for word for the hour and the day, as designed for a single child. Read against the 12 passages Ons had timed on the video: all 12 are there, each at the start time of its clip (up to 8 s before the person appears). One direction is wrong (22:02:08 "walks in", the person walks away), and the text lists the clips one by one without saying that there are 6 entries and 6 exits, although P09 found exactly those 12 events. One recording is not a quality figure; faithfulness and cost still need R15 labels.
- The sensitive-attribute rule is in the prompt only. The R02 filter lives in the backend package, which the worker cannot import; sharing it needs agreement with Boutheina.
