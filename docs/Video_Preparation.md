# P06 video preparation (partial)

Owner: Gheith Mahmoud (P06). Code: [`preparation.py`](../worker/src/recallcam_worker/preparation.py) and the [prepare stage](../worker/src/recallcam_worker/stages/prepare.py). Contracts: P01 v1.0 [`VideoSource`, `Chunk` and `FrameReference`](../shared/src/recallcam_shared/contracts/preparation.py). No contract change.

The stage reads the original recording, never the browser playback copy. It produces the recording timeline, **provisional** chunks and candidate frames in bounded batches. P09 (Ali) supplies the activity selection that finalizes chunk boundaries before dependent indexing.

## What it produces

| Output | Rule |
| --- | --- |
| `VideoSource` | FFprobe duration, size and average frame rate of the original, plus the recording start from the `videos` row. A missing frame rate is an explicit failure. |
| Timeline | `t` is seconds from the container start. `t_abs = recording_start + t`. Intervals are half-open. |
| Chunks | Fixed-length baseline from the job's `ProcessingConfig`: `chunk_duration_seconds` with `chunk_overlap_seconds`, so 10 s chunks start every 8 s. The last chunk is truncated to the recording. `chunk_id` is `{video_id}-{index:06d}`, `boundary_status` is `provisional`. |
| Candidate frames | One per `candidate_keyframe_interval_seconds` on a grid from 0 s. Each frame is the **first decoded frame at or after** its grid time. A grid time without a decodable frame before the end is not planned. Targets before a late video-stream start are skipped. |
| Frame IDs | UUIDv5 of revision, video, interval and grid index. A resumed or repeated job recomputes the same IDs. Overlapping chunks share their common frames, which are decoded once. |
| Frame images | JPEG at `videos/{video_id}/indexes/{revision}/frames/{frame_id}.jpg`. |
| Batch manifests | JSON at `videos/{video_id}/indexes/{revision}/prepare/{batch:06d}.json`, with the source, the batch's frames and the chunks whose last candidate frame is in this batch. Use `load_manifest` to read them back as validated P01 records. |

The storage paths sit under `videos/{video_id}/`, so the existing recording deletion and retention already remove them.

The chunk duration and the chunk step must be multiples of the keyframe interval, and the interval must be at least one source frame. Then every frame lies inside each chunk that lists it. Other settings are rejected with an explicit error rather than producing misaligned evidence.

## Decoding and validation

Each batch is one FFmpeg run. It seeks accurately to the batch, decodes the span and keeps only the requested frames. The decoded timestamps come from FFmpeg `showinfo`, not from the plan. Every frame must fall within one frame period after its target. Otherwise, or if any frame is missing or FFmpeg fails, the batch fails with a safe message that contains no paths. The same demuxer and protocol whitelists as the upload probe apply.

`source_frame_index` is nominal (`round(t × average rate)`): exact for constant-rate originals. Variable-rate originals with gaps longer than one frame period fail explicitly instead of receiving shifted timestamps.

## Checkpoints

The stage follows the [P03 rules](Worker_Orchestration.md#connecting-a-stage). For each batch it uploads the images, then the manifest, then calls `writer.save` with cumulative frames, the known total and unit `frames`. On resume it recomputes the plan, skips committed batches and rewrites only the remaining ones under the same keys.

The default batch is 64 frames and the per-batch FFmpeg time limit is 600 s. Both are constructor parameters of `PrepareStage`.

## Pending and proposals

- **Not registered in `STAGES`.** Live admission needs all seven stages and P15 publication (Mohamed Elgheith).
- **Proposal: PostgreSQL tables for chunks and frames.** Today the durable P06 outputs are the object-storage manifests referenced by P03 checkpoints. The specification keeps pipeline records in PostgreSQL. I propose `chunks` and `frames` tables keyed by revision and ID, written through the checkpoint `persist` callback, in a migration ordered by Mohamed Elgheith.
- **Proposal: `frames_per_batch` in `ProcessingConfig`.** Today it is a stage parameter. Adding it to the effective settings changes the P01 contract, so it needs Mohamed Elgheith's approval and a schema bump.
- **Final boundaries.** Adaptive chunking and static-period merging wait for P09 activity selection (Ali).
- **Frame rate for R06.** The baseline grounding in the specification uses per-second frame embeddings. The default 2 s candidate grid is coarser; the R06 sampling choice must be agreed with Boutheina (R07 shares the contract).

## Status

18 December 2026 · [`tests/test_preparation.py`](../tests/test_preparation.py) passed (19 tests) in the development backend container with FFmpeg 5.1. Ruff and Black passed. The checks cover:

- chunk and frame planning, boundaries, truncation, late stream start, rejected settings and batch ownership;
- deterministic, revision-scoped IDs;
- extraction compared pixel for pixel with a full decode on generated H.264 clips, at both a 25 fps rate and an NTSC (29.97 fps) rate;
- missing and undecodable frames;
- the stage over the P03 writer interface with fake storage, including resume after a checkpoint.

The full local pipeline (`python scripts/check.py`) then passed on Windows with Docker Desktop: 578 tests, 37 contracts, migrations, service checks and cleanup.

The clips are FFmpeg test patterns. No real footage, object storage, PostgreSQL job, ingestion throughput (≥ 10× real time in M1) or camera-day was tested.
