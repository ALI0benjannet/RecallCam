# P06 video preparation (partial)

Owner: Gheith Mahmoud (P06). Code: [`preparation.py`](../worker/src/recallcam_worker/preparation.py) and the [prepare stage](../worker/src/recallcam_worker/stages/prepare.py). Contracts: P01 v1.0 [`VideoSource`, `Chunk` and `FrameReference`](../shared/src/recallcam_shared/contracts/preparation.py). No contract change.

The stage reads the original recording, never the browser playback copy. It produces the recording timeline, **provisional** chunks and candidate frames in bounded batches, and streams frames at the CV sampling rate for perception (P08). P09 (Ali) supplies the activity selection that finalizes chunk boundaries before dependent indexing.

## What it produces

| Output | Rule |
| --- | --- |
| `VideoSource` | FFprobe duration, size and average frame rate of the original, plus the recording start from the `videos` row. A missing frame rate is an explicit failure. |
| Timeline | `t` is seconds from the container start. `t_abs = recording_start + t`. Intervals are half-open. |
| Chunks | Fixed-length baseline from the job's `ProcessingConfig`: `chunk_duration_seconds` with `chunk_overlap_seconds`, so 10 s chunks start every 8 s. The last chunk is truncated to the recording. `chunk_id` is `{video_id}-{index:06d}`, `boundary_status` is `provisional`. |
| Candidate frames | One per `candidate_keyframe_interval_seconds` on a grid from 0 s. Each frame is the **first decoded frame in `[target, target + window)`**, where the window is one CV slot (`frame_window(cv_fps, interval)`: 0.2 s at 5 FPS, capped at the interval). This is the CV stream's rule, so both pick the same picture. A grid time without a decodable frame before the end is not planned. Targets before a late video-stream start are skipped. |
| Frame IDs | UUIDv5 of revision, video and the target instant in microseconds: the ID of "the first decoded frame in this target's window". A resumed or repeated job recomputes the same IDs. Overlapping chunks share their common frames, which are decoded once. A CV frame and a candidate frame at the same instant share one ID, and the same picture and time. |
| Frame images | JPEG at `videos/{video_id}/indexes/{revision}/frames/{frame_id}.jpg`. |
| Batch manifests | JSON at `videos/{video_id}/indexes/{revision}/prepare/{batch:06d}.json`, with the source, the batch's frames and the chunks whose last candidate frame is in this batch. Use `load_manifest` to read them back as validated P01 records. |

The storage paths sit under `videos/{video_id}/`, so the existing recording deletion and retention already remove them.

The chunk duration and the chunk step must be multiples of the keyframe interval, and the interval must be at least one source frame. Then every frame lies inside each chunk that lists it. Other settings are rejected with an explicit error rather than producing misaligned evidence.

## Decoding and validation

Each batch is one FFmpeg run, bounded on the input side (`-ss` and `-t` before `-i`; until 21 Dec 2026 `-t` was an output option that the select filter never reached, so every batch decoded to the end of the original, [measured](Perception_Evaluation.md#speed-and-memory-p17) at 3× the cost on a 3-minute video). It seeks 1 s before the batch (byte-seeking demuxers such as MPEG-PS can land on the next keyframe), and not at all when that position is 0 s. It orders frames by presentation time (`-fflags +igndts`), decodes the span and keeps the first frame of each target's window. The decoded timestamps come from FFmpeg `showinfo`, not from the plan, so each frame keeps its real time. A target with no frame in its window is skipped, as the CV stream skips an empty slot: its ID stays in the chunk's `candidate_frame_ids`, which P09 recomputes from the same plan, but P09 never selects it because its CV slot is empty too. Missing targets that cover more than `CV_MAX_GAP_SECONDS` (2 s, the CV limit), a batch with no frame, a frame outside every window, or an FFmpeg failure fail the batch with a safe message that contains no paths. The same demuxer and protocol whitelists as the upload probe apply.

**Late first frame and start seek (MEVID, 26 Dec 2026).** All five MEVID jobs failed at prepare with "Decoded 62 of 64 candidate frames". The G419 originals are H.264 with B-frames in AVI, without presentation times. FFmpeg dates the first picture 0.067 s, two frames of reordering delay, outside the one-frame window that candidate frames used until then. And `-ss 0` on such a file drops every picture before the second keyframe (2.067 s), so the 2 s target was empty too, and the CV stream's first slots with it. Both extractions now skip `-ss` at 0 s, and candidate frames use the CV slot window. On the real `2018-03-07.16-50-00.16-55-00.school.G419.r13.avi`, the first batch then gives 64 of 64 frames, the first at 0.067 s with the ID of target 0 s, and the frames shared with the CV stream have the same times. Over a whole 5-minute video of each of the five MEVID cameras (G419, G420, G421, G423, G424, the first file listed for each in `configs/footage/mevid-sample/videos.csv`), both extractions are complete: 150 or 151 candidate frames and 1,500 to 1,502 CV slots per video, none missing, and every candidate frame is also a CV frame with the same time. These runs called the two extractions directly, not full jobs. [Test](../tests/test_frame_window.py), on an AVI that reproduces both effects.

**Video shorter than its container.** When another track, usually audio, runs longer than the pictures, the container duration overshoots the last frame. FFprobe's video stream duration (or the Matroska/WebM `DURATION` tag) gives `MediaInfo.video_end`. Both stages pass it as `video_end` to `plan_preparation` and `plan_cv_batches`, so frames and CV slots are planned only where pictures exist. Chunks still span the whole recording, so the timeline and chunk IDs do not change. Without a stream duration the container duration is used, as before. Ali found the case on a CITIC capture: an audio track 18 ms longer than the video ([Perception_Evaluation.md](Perception_Evaluation.md)).

`source_frame_index` is nominal (`round(t × average rate)`): exact for constant-rate originals. Candidate frames and the CV stream below tolerate the same short holes and late starts, and both keep real decoded times instead of shifting them onto the grid.

**MPEG-1 / MPEG-PS (`.mpg`).** Found on a real `Walk1.mpg` that failed at perception (21 Dec 2026, Ali). Two FFmpeg behaviours: seeking to a batch start landed on the next keyframe and lost the frames before it; and after a seek, decode times put each picture one frame late (the 5.20 s slot showed the 5.16 s picture). Both extractions now seek 1 s early and use presentation times, so a candidate JPEG and a CV frame with the same ID show the same picture ([test](../tests/test_cv_stream_irregular.py)). MPEG-PS carries times on some packets only; right after a timestamp discontinuity FFmpeg's interpolated time can differ by one frame with the decode start point.

## CV frame stream for perception (P08)

`plan_cv_batches` and `iter_cv_frames` give Ali's perception stage the frames at `ProcessingConfig.cv_fps` (5 FPS initially) **without storing them**. At 5 FPS an eight-hour camera-day is 144,000 frames.

```python
batches = plan_cv_batches(source, video_start=info.relative_video_start,
                          video_end=info.video_end, cv_fps=config.cv_fps,
                          frames_per_batch=150)
for batch in batches[resume_from:]:
    for frame in iter_cv_frames(original, source, batch, settings, cv_fps=config.cv_fps,
                                timeout_seconds=600, scale_width=None, pixel_format="bgr24"):
        frame.reference   # P01 FrameReference: frame_id, t, t_abs, original width/height
        frame.image       # packed bytes, frame.width x frame.height, rgb24 / bgr24 / gray
    writer.save(batch.index, ...)   # P08 owns its checkpoint and outputs
```

- **Slots.** Slot `k` covers `[k / cv_fps, (k + 1) / cv_fps)`. Each slot yields the first decoded frame in it, with ID `frame_id(source, k / cv_fps)`. Batches are slot-aligned, so a resumed batch reproduces the same frames and IDs.
- **Shared IDs.** With the default settings and a source at or above the CV rate, every candidate keyframe (2 s grid) is also a CV frame, with the same `frame_id`. Detections and tracks can cite the stored JPEG of those frames directly.
- **Viewpoint.** `scale_width` reduces the delivered image (even dimensions, aspect kept). `FrameReference.width/height` stay those of the original, because P01 boxes are normalized to the original viewpoint.
- **Checks.** Timestamps come from FFmpeg `showinfo`, and each delivered frame keeps its real decoded time. A slot without a decoded frame is skipped: variable-rate holes, a late first frame, duplicate timestamps (0.0 s gaps) or a source slower than the CV rate. A run of empty slots longer than `max_gap_seconds` (`CV_MAX_GAP_SECONDS`, 2 s), inside a batch or at either end, fails as a damaged or truncated original, as does a batch with no frame. Until 21 December 2026 every expected slot had to be present and start within one source frame period; that refused real MPEG-1 and variable-rate originals. Failures, timeouts and early consumer exits stop and reap the FFmpeg process.
- **Indicative speed.** On a 2-minute 1280×720 H.264 test pattern (16 CPU threads in the container), the stream ran at 27× real time at full size and 30× at 640 px wide; candidate JPEG extraction ran at 101×. These are not measurements on real footage or the reference machine.

## Checkpoints

The stage follows the [P03 rules](Worker_Orchestration.md#connecting-a-stage). For each batch it uploads the images, then the manifest, then calls `writer.save` with cumulative frames, the known total and unit `frames`. On resume it recomputes the plan, skips committed batches and rewrites only the remaining ones under the same keys.

The default batch is 64 frames and the per-batch FFmpeg time limit is 600 s. Both are constructor parameters of `PrepareStage`.

## Pending and proposals

- **Production registration implemented; acceptance pending.** The [full runtime](Full_Processing_Pipeline.md) registers `configured_prepare_stage(factory, storage, settings)` as the job-bound handler, like Ali's P08/P09 and the P10/P11/P13/P14 factories: it uses the job's captured runtime settings (`writer.execution_settings`), looks the recording up in PostgreSQL, and fences every frame and manifest upload with the P03 video lock (`FencedStorage`). The lookup refuses a recording being deleted, one on another camera, or one whose stored object differs from the job's source.
- **Proposal: PostgreSQL tables for chunks and frames.** Today the durable P06 outputs are the object-storage manifests referenced by P03 checkpoints. The specification keeps pipeline records in PostgreSQL. I propose `chunks` and `frames` tables keyed by revision and ID, written through the checkpoint `persist` callback, in a migration ordered by Mohamed Elgheith.
- **Proposal: `frames_per_batch` in `ProcessingConfig`.** Today it is a stage parameter. Adding it to the effective settings changes the P01 contract, so it needs Mohamed Elgheith's approval and a schema bump.
- **Final boundaries.** Adaptive chunking and static-period merging wait for P09 activity selection (Ali).
- **CV stream integration.** P08 (Ali) decides the batch size, resolution and pixel format, and owns the perception checkpoints that use the stream.
- **Frame rate for R06.** The baseline grounding in the specification uses per-second frame embeddings. The default 2 s candidate grid is coarser; the R06 sampling choice must be agreed with Boutheina (R07 shares the contract).

## Status

18 December 2026 · [`tests/test_preparation.py`](../tests/test_preparation.py) passed (31 tests) in the development backend container with FFmpeg 5.1. Ruff and Black passed. The checks cover:

- chunk and frame planning, boundaries, truncation, late stream start, rejected settings and batch ownership;
- deterministic, revision-scoped IDs;
- extraction compared pixel for pixel with a full decode on generated H.264 clips, at both a 25 fps rate and an NTSC (29.97 fps) rate;
- missing and undecodable frames;
- the stage over the P03 writer interface with fake storage, including resume after a checkpoint.
- the CV stream: slot alignment, one frame per slot compared pixel for pixel with a full decode, shared IDs with candidate frames, non-integer and slower source rates, downscaling, missing and undecodable frames, and early consumer exit.

21 December 2026 · Job-bound stage: `configured_prepare_stage` fences every upload and uses the captured data folder; the recording lookup refuses another camera, a missing size, a deleting recording and another stored object. 8 new tests, 45 in all.

20 December 2026 · Audio longer than the video: generated MP4 and MKV clips with audio 0.5 s longer than the pictures. Planned from the container duration, the CV stream fails as on the CITIC capture; with `video_end`, every planned CV frame and candidate frame is decoded and the chunks still end at the recording's end. The 6 new tests are in `tests/test_preparation.py`, 37 in all.

The full local pipeline (`python scripts/check.py`) then passed on Windows with Docker Desktop: 590 tests, 37 contracts, migrations, service checks and cleanup.

The clips are FFmpeg test patterns. No real footage, object storage, PostgreSQL job, camera-day or reference-machine throughput (≥ 10× real time in M1) was tested.

18 December 2026 integration check: P06 was merged first, then the updated main was merged into P05. The sole conflict was in adjacent Feature_Status rows and was resolved preserving both feature updates and the P08 handoff. The combined `python scripts/check.py` run passed on macOS ARM64 with 616 tests, all 37 contracts, migration/schema checks, frontend production build, service checks and disposable cleanup. The real-footage and live-stage limitations above remain.
