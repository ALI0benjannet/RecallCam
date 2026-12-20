# Structured events (P09, part 1)

Owner: Ali. Status: implemented and tested (see [Verification](#verification)). The second part of P09 is [activity and redundancy selection](Activity_Selection.md).

P09 turns the [P08 trajectories](Perception.md) into the P01 `Event` records required by M2, using the job's [P07 camera configuration](Camera_Lines_and_Zones.md) from its snapshot. Events and tracks are stored in PostgreSQL so counts per period are answerable by SQL alone.

## Rules

Positions use the **ground point** of a box (bottom centre) for lines and zones, and the box centre for stationarity.

| Event | Rule |
| --- | --- |
| `ENTRY` / `EXIT` | The ground point crosses a line segment. A side only counts once the point is at least `line_margin` (0.01) from the line, so jitter on the line produces no crossings. Movement beside the segment's ends is not a crossing. Direction follows `entry_direction`, with the [P07 side convention](Camera_Lines_and_Zones.md#line-direction-entry_direction). Dated at the first frame clearly on the new side. |
| `ZONE_ENTER` / `ZONE_EXIT` | Zone membership changes for `zone_confirm_frames` (2) consecutive observations; dated at the first frame of the change. A track first seen inside a zone starts inside without `ZONE_ENTER`, because its entry was not observed. |
| `DWELL` | A stay of at least `dwell_seconds` (30 s) in a zone, from the confirmed entry (or first observation) to the exit or the end of the track. Carries `zone_id`. |
| `STOP` | A car, motorcycle or bicycle whose centre stays within `stop_drift` (0.15 box heights) of its anchor for at least `stop_seconds` (10 s). The first frames of slow movement still fall within the tolerance, so the end can be a few frames late. |
| `LOITERING` | A person whose centre stays within `loiter_radius` (0.08 of the frame) of an anchor for at least `loiter_seconds` (120 s). |

Duration events are emitted when they end: exit, movement, or the end of the track. A track that ends while still inside a zone closes its dwell at its last observation. The values above are initial settings (`EventSettings`) to evaluate on P05 camera-days; the specification does not prescribe them.

Each event cites every P06 chunk that contains its instant, or overlaps its interval. Overlapping chunks therefore share an event, and `count()` must count distinct `event_id`s. `event_id` is UUIDv5 of the revision, configuration, type, track, line or zone and start time, so a replayed batch reproduces the same IDs. Because the revision is part of the ID, `event_id` is globally unique and serves as the table key: another producer writing to `events` must also derive revision-scoped IDs. `confidence` is the detection score at the crossing, or the mean over the interval.

## Storage (migration 0009)

| Table | Key | Indexed columns | `record` |
| --- | --- | --- | --- |
| `tracks` | `(index_revision_id, video_id, track_id)` | object class, start/end time, colours, camera | P01 `Track` |
| `events` | `event_id` | type, time, revision, camera, track, line, zone, configuration | P01 `Event` |

`video_id` cascades on delete, so recording deletion and retention remove both. Rows are written with `session.merge` inside the [P03 checkpoint transaction](Worker_Orchestration.md) of their batch, so a replay never duplicates them. [`database/perception.py`](../shared/src/recallcam_shared/database/perception.py) provides `save_perception`, `load_tracks` and `load_events`.

Example count of entries for one published revision and period:

```sql
SELECT count(*) FROM events
WHERE index_revision_id = :revision AND event_type = 'ENTRY'
  AND t_abs >= :start AND t_abs < :end;
```

## Pipeline

[`events.py`](../worker/src/recallcam_worker/events.py) holds `EventExtractor`. [`PerceptionStage`](../worker/src/recallcam_worker/stages/perception.py) runs it after P08 on each batch's confirmed observations, in time order, and closes the intervals of tracks that ended in the batch. Its state is saved in the batch manifest as `event_state` beside the P08 `state`. Each manifest now also lists that batch's `events`. Chunk windows come from the same `plan_preparation` call as P06, so the chunk IDs match.

## Handoffs

- **Boutheina (R03/R05).** The `EventStore` SQL adapter can query `events` joined to `tracks` on `(index_revision_id, video_id, track_id)` for subject filters (class, colours, carried bags in `record`). Restrict to published revisions through R04.
- **Ons (P12, R11).** Events and tracks of a revision are available with `load_events` and `load_tracks`.
- **Mohamed Elgheith (P03/P15).** The stage persists through `writer.save(..., persist=...)` and reads `writer.camera`; it stays unregistered until P09 selection and the other stages are complete.

## Verification

18 December 2026, on `feat/p09-events-selection` based on `origin/main` at `9756a00`:

- `tests/test_events.py` (13): entry and exit, jitter on the line, passing beside it, zone enter/exit dating, a one-frame blip, dwell minimum, tracks starting inside a zone, vehicle stop with movement, loitering versus walking, P01 validity with overlapping chunks, deterministic IDs, JSON resume equal to an uninterrupted run, and refusal of other settings or configurations.
- `tests/test_perception_stage.py`: a real FFmpeg clip where the figure crosses a vertical line yields exactly one `ENTRY` at 4.0–4.4 s in the manifest and in the persisted rows; after a crash and resume, the rows equal those of the uninterrupted run.
- `tests/test_perception_database.py` (PostgreSQL): idempotent saves, round trip, SQL counts per type and revision, and cascade on recording deletion.

- Full local gate (`python scripts/check.py`): PASS, 889 passed and one pre-existing opt-in skip, including the PostgreSQL tests and migration 0009 without schema drift.

**Real footage (20 Dec 2026).** On nine CITIC-MTMC indoor runs with YOLO11n, 36 true line crossings gave 36 predicted, each within 0.8 s (count error 0 %). See [Perception evaluation](Perception_Evaluation.md). The sample is small, so this does not yet show an error below a few percent.

Not yet verified: the M2 target on P05 camera-days with denser scenes, zone and stop/loitering accuracy, and threshold tuning.
