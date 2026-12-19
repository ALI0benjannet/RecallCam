# Activity and redundancy selection (P09, part 2)

Owner: Ali. Status: implemented and tested (see [Verification](#verification)). It runs inside the perception stage after [P08 tracking](Perception.md) and [P09 events](Events.md). The stage is not registered in `STAGES` yet.

For every P06 chunk, P09 writes the **final** P01 `Chunk` and a P01 `FrameSelection`. P10 embeds the selection's `visual_frame_ids` and P11 captions its `vlm_frame_ids` with the cited `event_ids` as context. All selected frames are P06 candidate keyframes, whose JPEGs are stored.

## Chunk boundaries

Chunks keep the P06 baseline from `ProcessingConfig`: 10 s chunks every 8 s (2 s overlap), a keyframe every 2 s, the last chunk truncated. P09 sets `boundary_status` to `final` without moving boundaries.

Static periods are **compressed through the selection**, with one representative visual frame and no VLM request, rather than by merging chunks. Merging would renumber chunk IDs that events and evidence already cite. The specification allows this: compression reduces repeated work, not elapsed source time, and static chunks keep their representation and time coverage. Adaptive merging remains possible later as a coordinated change with Gheith Mahmoud (P06 boundaries) and Boutheina (index and retrieval windows).

## Status and reasons

| Status | When | VLM frames | Visual frames |
| --- | --- | --- | --- |
| `active` | `new_track`, `line_crossing`, `zone_change`, `motion` (a track moves ≥ 0.03 in the chunk) or `object_change` (a track's last sighting) | Selected below | Every non-redundant keyframe |
| `uncertain` | No tracked activity, but `scene_change` (mean luminance difference ≥ 12 between consecutive keyframes, possibly a detector miss) or a due `fallback_check` | Selected below | Every non-redundant keyframe |
| `static` | Otherwise | None, with `caption_skip_reason` | One representative (middle keyframe) |

- `dwell` is recorded for chunks covered by a stay (dwell, stopped vehicle or loitering), whether closed or still open and already longer than its minimum. It does not make a chunk active: a person standing still or a parked car keeps its facts without repeated, equivalent captions.
- `caption_skip_reason` is `equivalent_view` when tracked objects or a stay are present, otherwise `unchanged_scene`.
- **Fallback check.** When no chunk has had VLM frames for `fallback_interval_seconds` (300 s), measured from the end of the last checked chunk, the next static chunk becomes `uncertain` with one VLM frame. Object classes the detector ignores, or that it misses, are therefore still looked at periodically.

These are the cases of the [Sequential pipeline table](Sequential_Pipeline.md#32-separate-activity-selection-from-redundancy-removal); each has a test.

## Frame choice

- **Priorities.** For each crossing or zone change, the keyframes just **before and just after** it, so temporal claims never rest on one still. Then the keyframes after a track's first appearance, around its last sighting, and at scene changes.
- **Redundancy.** A keyframe is dropped from the visual set when it shows the same tracks at almost the same positions (< 0.03) and its 16 × 9 luminance signature differs by less than 6 from the last kept keyframe. `redundant_frames_removed` is the number of keyframes left out of the visual set.
- **VLM frames** are the highest-priority non-redundant keyframes, up to `max_vlm_frames` (4), in time order. A priority keyframe dropped as redundant can still take a free place.

The specification fixes no VLM image rate; thresholds and the cap are `SelectionSettings` values to evaluate on P05 camera-days.

## Streaming and checkpoints

Signatures are computed from the CV frames that coincide with keyframes while P08 reads the stream, so no image is decoded twice. A chunk is finalized once the stream is `finalize_lag_seconds` (4 s, longer than the 3 s tracker buffer) past its end, so only a few chunks are held at a time. The `selection_state` is saved in each batch manifest with the P08 and event states, and a resumed job produces identical records.

A chunk's `event_ids` are the events known when it is finalized: every crossing and zone change, and stays that have already ended. A longer stay is still linked to the chunk through its own `Event.chunk_ids`.

## Outputs

Each [perception manifest](Perception.md#outputs-and-checkpoints) now also contains:

| Key | Content |
| --- | --- |
| `chunks` | P01 `Chunk` records finalized in this batch (`boundary_status: final`). |
| `selections` | The matching P01 `FrameSelection` records. |
| `selection_state` | The selection builder state. |

`load_manifest` in [`stages/perception.py`](../worker/src/recallcam_worker/stages/perception.py) validates them. PostgreSQL tables for chunks and selections are not added here; they belong with the P06 chunk/frame table proposal.

## Handoffs

- **Gheith Mahmoud (P06, P10).** Final boundaries equal the P06 baseline. P10 receives `VisualInputs(chunk, selection, frames)` with the stored JPEGs of `visual_frame_ids`.
- **Mohamed Elgheith (P11).** `CaptionInputs(chunk, selection, frames, tracks, events)` with the JPEGs of `vlm_frame_ids` and exactly the events in `event_ids`. Static chunks carry a skip reason and need no request.
- **Boutheina (R03/R06).** Retrieval windows are the unchanged P06 chunks.

## Verification

19 December 2026, on `feat/p09-activity-selection` based on `origin/main` at `f7f47b9`:

- `tests/test_selection.py` (13), on rendered 5 FPS scenes. The cases are: an empty corridor, a parked car, a person crossing a line (keyframes before and after), a person standing still, a bag left behind, a scene change without detections, fallback checks, redundancy and the VLM cap, resume from JSON state at every batch, refusal of other settings or plans, signatures, and **acceptance by the P10 `ordered_frames` and P11 `prepare` functions**.
- `tests/test_perception_stage.py`: on a real FFmpeg clip, the figure crossing a line yields one final chunk, `active` with `new_track`, `line_crossing` and `motion`, citing the `ENTRY` event, with 1–4 VLM keyframes. After a crash and resume, the manifests are byte-identical.

- Full local gate (`python scripts/check.py`): PASS, 902 passed and one pre-existing opt-in skip.

Not yet verified: selection quality on real footage (missed events, caption usefulness, request volume) and threshold tuning. A run with real YOLO weights was done for P08 only.
