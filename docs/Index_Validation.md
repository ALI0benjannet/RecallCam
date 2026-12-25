# P14 index revision validation (partial)

Owner: Gheith Mahmoud (P14). Code: [`revision_validation.py`](../worker/src/recallcam_worker/revision_validation.py), the [finalize stage](../worker/src/recallcam_worker/stages/finalize.py) and `StoredRevisionSource` / `configured_finalize_stage` in [`index_sources.py`](../worker/src/recallcam_worker/index_sources.py). Contract: P01 v1.0 `IndexValidationResult` and `IndexChecks`, unchanged.

P14 decides whether a revision may be published. It reads what the stages actually stored and what Qdrant actually holds for the revision, never a producer's claim. The result goes to Mohamed Elgheith's P15 publisher through the existing P03 callback: `DurableCheckpoints.completed` publishes only a valid result for this video and revision, after every other stage succeeded.

## Inputs

`StoredRevisionSource` loads, from committed stages of the same job only:

- the P06/P09 handoff through the P11 loader: source, final chunks, selections, frames, tracks and events;
- every P10 visual manifest and every P13 text manifest, in batch order;
- P11 caption outputs and P12 summaries from PostgreSQL;
- the recording's `recording_timezone`, used to re-plan the summary windows.

A missing or uncommitted stage, a checkpoint of another job, or a missing or reordered batch stops the stage before any check.

## Checks

Each P01 check fails independently and adds a reason. At most 50 reasons are kept. They name chunks, points or collections, never storage paths or credentials.

| Check | Fails when |
| --- | --- |
| `timeline_consistent` | Records mix recordings, cameras or revisions; chunk indices are not 0..n-1; a chunk, caption, summary, track, visual reference, frame or event lies off `recording_start + t` or past the recording. |
| `chunk_coverage_complete` | No final chunk, a provisional boundary, a late first chunk or an early last chunk (beyond one keyframe interval), a gap between chunks, or selections that do not cover exactly the final chunks. |
| `tracks_and_events_valid` | Repeated track or event IDs; an event citing an unknown chunk or track, or lying outside its chunks or its track; a selection citing an unknown event. |
| `visual_embeddings_complete` | Not exactly one P10 embedding per final chunk; another model, version, space, size, collection or time range; frames differing from the selection; a Qdrant point missing or with another vector; any other point of the revision in the collection. |
| `caption_coverage_complete` | Not exactly one P11 output per final chunk; an output built from other chunk or selection records; a caption where none was selected or none where one was; a skipped chunk that is not static with a reason. |
| `text_embeddings_complete` | Caption or summary points in the P13 manifests or in Qdrant differ from the stored captions and summaries; a reference with another model, space or time; a wrong vector size; stale extra points of the revision. |
| `lexical_index_complete` | A caption or summary without its BM25 entry, weights differing from its text, or extra entries for the revision. |
| `summaries_complete` | The stored summaries differ from the windows P12's `plan_windows` plans for the revision (ten minutes, hour, day), by ID, level, child chunks or time span. |
| `evidence_references_valid` | A chunk cannot form the P01 `IndexedChunk` (keyframes, caption, tracks, events, visual and caption vectors, summaries all consistent); a caption cites unknown frames; a summary cites unknown captions, events or summaries; a stored filter payload differs from the one recomputed from the sources. |

A malformed stored record fails its check instead of crashing the validation, for example a Qdrant point whose vector is missing, null or not a list.

## Stage behaviour

The finalize stage validates, writes the result to `videos/{video_id}/indexes/{revision}/finalize/000000.json` and saves one checkpoint, then returns the result. A resumed stage validates again against current state; it never reuses an earlier verdict.

An invalid result makes `completed` raise, so the stage fails with the generic public message. The reasons stay in the stored result manifest. The revision stays `staged` and an earlier published revision stays visible.

`configured_finalize_stage(factory, storage, settings)` reads Qdrant from the effective settings. The [production runtime](Full_Processing_Pipeline.md) now registers this factory and supplies a fresh claim-bound P15 publisher. Standalone runner defaults stay inert. Real indexing/publication acceptance is pending.

## Timeline and coverage policy

- **Summary time zone.** Windows are re-planned in the recording's `recording_timezone`. The configured P12 source uses this exact saved field too. The local deployment uses `Africa/Tunis`; there is no missing timezone agreement or new timezone feature.
- **Coverage tolerance.** The first chunk may start, and the last may end, up to one `candidate_keyframe_interval_seconds` away from the recording bounds, as P06 plans them.

## Pending

- **Cleanup/registration.** [P15](Index_Cleanup.md) now inventories and cleans superseded/deleting revisions. Failed staged work remains available for retries until retired or its recording is deleted. The configured finalize factory uses fenced uploads. [Production registration](Full_Processing_Pipeline.md) and the shared recording-clock binding are implemented; user-run acceptance remains pending.
- **Acceptance** of the connected stages, real artifacts/services, validation and per-claim publication.

## Status

20 December 2026, on `feat/p14-index-validation`, based on main `e7285ad`:

- 9 tests on PostgreSQL. A whole revision is built from stored P06/P09 manifests, P10, the real P11 stage with a mocked VLM, P12 summaries planned like P12, and P13, with fake encoders and an index that stores the exact JSON P13 sends Qdrant. It validates, is written to the finalize manifest and is **published by the real P15 publisher**: the revision becomes `published` and the job `succeeded`.
- Each negative case breaks one output and fails only its check: a missing visual point, a stale caption point, a missing summary point, altered BM25 weights, an altered stored payload. Missing summaries, a missing caption output, a chunk gap and an orphan event fail their checks. An invalid result is not published: the revision stays `staged`.
- The live Qdrant test now also covers reads of an absent collection.

No real recording, model or live Qdrant revision was validated end to end.
