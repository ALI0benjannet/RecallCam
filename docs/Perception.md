# Perception: detection, tracking and attributes (P08)

Owner: Ali. Status: implemented and tested with an oracle detector, real FFmpeg decoding and a real YOLO11n run (see [Verification](#verification)). [`configured_perception_stage`](#configured-stage) builds it from a job's captured settings; it is now registered in the [production runtime](Full_Processing_Pipeline.md), with full-flow acceptance pending. It also runs the [P09 events](Events.md); P09 activity selection consumes its outputs next.

P08 reads the [P06 CV frame stream](Video_Preparation.md#cv-frame-stream-for-perception-p08) at `ProcessingConfig.cv_fps` (5 FPS initially). It detects people, vehicles and bags, tracks them across the whole recording, names their colours and links bags to the people carrying them.

## Components

| Module | Role |
| --- | --- |
| [`perception.py`](../worker/src/recallcam_worker/perception.py) | `Detector` interface, `PerceptionEngine` (detections → tracks → P01 records) and its checkpoint state. |
| [`tracking.py`](../worker/src/recallcam_worker/tracking.py) | ByteTrack: Kalman filter, two-pass association with low-score recovery, Hungarian assignment, JSON state. |
| [`colours.py`](../worker/src/recallcam_worker/colours.py) | HSV naming of the eleven P01 colours, region sampling and per-track votes. |
| [`yolo_detector.py`](../worker/src/recallcam_worker/yolo_detector.py) | YOLO adapter (Ultralytics) implementing `Detector`. |
| [`stages/perception.py`](../worker/src/recallcam_worker/stages/perception.py) | `PerceptionStage`: P03 batches, manifests, resume. `configured_perception_stage`: the job-bound factory. |
| [`cv_weights.py`](../worker/src/recallcam_worker/cv_weights.py) | Resolves and verifies the weights pinned by `cv_model`. |
| [`contracts/track_observations.py`](../shared/src/recallcam_shared/contracts/track_observations.py) | `TrackObservation`: the trajectory handoff to P09. |

## Detection

Any object implementing `Detector.detect(frames) -> list[list[RawDetection]]` can be used. Boxes are normalized `(x1, y1, x2, y2)` in the original viewpoint, so a downscaled stream (`scale_width`) gives the same coordinates.

`YoloDetector` maps COCO classes to P01: person, bicycle, car, motorcycle, backpack, handbag and suitcase. Buses and trucks become `car`, because P01 has a single four-wheeled vehicle class. It runs with a low confidence threshold (0.1) so ByteTrack can use weak detections. It needs `bgr24` frames, the optional `perception` extra and a local weights file. `CV_DEVICE` selects `auto`, `cpu`, `cuda` or `mps`.

**Licence.** Ultralytics is AGPL-3.0; Mohamed Elgheith approved its use for this project
on 18 December 2026. P04 now packages the official `ultralytics-opencv-headless` variant
of the same 8.4.248 release, retaining the `ultralytics` Python API, alongside CPU
PyTorch/torchvision in the worker lock/image. Its [offline runtime and full local gate](Containers.md#cv-runtime-verification)
passed on 19 December 2026 (889 tests, one opt-in skip). The `perception` extra selects
this headless distribution; install only one Ultralytics/OpenCV variant per environment. `YoloDetector` disables
sync before model construction, including with an existing settings/cache file. A
different detector can still implement the same port.

### Configured stage

`configured_perception_stage(factory, storage, settings)` returns the P03 stage handler, built the same way as the [P11 caption stage](VLM_Captions.md). For each job it:

1. binds the job's captured runtime policy with `writer.execution_settings`, so `CV_DEVICE` is the value captured at admission, not the current deployment value;
2. resolves the weights named by the job's `cv_model` in `CV_WEIGHTS_DIR` and checks their hash;
3. loads the detector once for the video and runs `PerceptionStage`, with the recording looked up in PostgreSQL as P06 does. Manifest uploads go through `FencedStorage`, so they take the P03 video lock like P11 and P13 writes: a writer that lost its claim, or a stage that is no longer active, cannot upload.

**Pinning.** `cv_model.model_id` is a bare file name (`.pt`, `.onnx`, `.engine` or `.torchscript`). `cv_model.model_version` is `sha256:<64 lowercase hex>` of that file. Paths, other version formats, a missing file or a different hash fail the job before any footage is read. Detection IDs already include `model_id@model_version`, so the hash makes them identify the exact weights. Nothing is downloaded at run time; the worker image runs Ultralytics offline.

`CV_WEIGHTS_DIR` defaults to `models/cv` (ignored by Git). In Compose it is `/home/app/.cache/recallcam/cv`, on the `model_cache` volume. To install YOLO11n:

```powershell
docker compose cp yolo11n.pt worker:/home/app/.cache/recallcam/cv/yolo11n.pt
```

Then set `"cv_model": {"model_id": "yolo11n.pt", "model_version": "sha256:0ebbc80d4a7680d14987a577cd21342b65ecfd94632bd9a8da63ae6417644ee1"}` in the processing profile.

## Tracking

ByteTrack (Zhang et al., ECCV 2022) with its default thresholds:

- High-score detections (≥ 0.5) associate first with tracked and recently lost tracks, by IoU fused with the score.
- Low-score detections (0.1–0.5) then recover tracks that were visible on the previous frame, for example during partial occlusion.
- A new track starts from a detection ≥ 0.6 and is confirmed by a second detection. On the first frame of a recording, tracks are confirmed immediately.
- A lost track is kept for `lost_seconds` (3 s, 15 frames at 5 FPS) and then ends.
- Tracks only associate with detections of their own class.

The whole recording is one continuous stream, so overlapping P06 chunks cannot duplicate observations. Track IDs are integers from 0, unique per video and index revision.

## Attributes and association

- **Colours.** Person: upper body (25–75 % width, 18–48 % height of the box) and lower body (28–72 %, 55–85 %). Vehicles and bags: the central 60 % of the box. Pixels are sampled on a 16 × 16 grid and named in HSV; a low-saturation blue band (hue 195–250°, saturation 0.08–0.30, value 0.20–0.70) names faded denim blue instead of grey. A region needs 35 % agreement; a track needs at least three samples and 50 % agreement. Otherwise the colour stays unset, as P01 requires. Samples are taken every fifth frame of a track when the box is at least 40 px tall in the delivered frame.
- **Carried objects.** On each frame, a bag is counted with the person whose box, widened by 15 % on each side, contains at least half of the bag. A person carries a bag that spent at least half of its frames, and at least three frames, with them. The `CarriedObject` carries the bag's track ID, class, colour and that share as confidence.

## Outputs and checkpoints

One manifest per batch (default 150 frames) at `videos/{video_id}/indexes/{revision}/perception/{batch:06d}.json`. Recording deletion and retention already remove that prefix.

| Key | Content |
| --- | --- |
| `detections` | P01 `Detection` records: tracked detections, and untracked ones scoring at least 0.3. |
| `observations` | `TrackObservation`: frame, time, detection and box of each confirmed track on each frame. A track's first frame is emitted when the track is confirmed. |
| `tracks` | P01 `Track` records that **ended** in this batch; the last batch contains the rest. `t_end` is the last observation plus one CV frame period. `observation_frame_ids` lists the CV frames on the candidate-keyframe grid (one every 2 s), which share P06's stored JPEG frame IDs. |
| `state` | Tracker, pending observations and per-track summaries. |
| `events`, `event_state` | P09 events of the batch and the event extractor state; see [Events](Events.md). |
| `chunks`, `selections`, `selection_state` | Final chunks and P01 `FrameSelection` records finalized in the batch; see [Activity selection](Activity_Selection.md). |

Ending a track as soon as the tracker drops it keeps the state small on camera-day recordings. A closed bag is kept until every person it was seen with has been emitted, so the person's `carried` list can include it.

On resume, the stage reloads `state` from the last committed manifest and replays the remaining batches. Detection IDs are UUIDv5 of the revision, frame, model and rank, so a replay rewrites the same records. A checkpoint made with other perception settings, CV rate or CV model is refused.

## Handoffs

- **P09 (Ali).** Read the manifests with `load_manifest`. Use `observations` for trajectories with the P07 helpers (`crossing`, `point_in_zone`), and `tracks` for classes, durations and attributes. PostgreSQL tables for tracks and events, needed for SQL counts, belong to P09.
- **P01 (Mohamed Elgheith).** `TrackObservation` is additive and outside the v1 schema bundle. P01 `Detection` has no track reference, so P09 needs this record. It is proposed for adoption.
- **R05 cross-camera (Boutheina).** Track classes, time ranges, colours and carried bags are the appearance inputs. No face data is produced.

## Verification

18 December 2026, on `feat/p08-detection-tracking` based on `origin/main` at `1b14c5d`:

- `tests/test_tracking.py` (32): assignment optimality against brute force, gating, Kalman velocity, tentative and first-frame confirmation, crossing identities, occlusion recovery with low scores, buffer expiry, class separation, JSON state round trip equal to an uninterrupted run.
- `tests/test_colours.py` (17): the eleven colours including navy and brown, RGB/BGR order, uncertain regions and votes.
- `tests/test_perception.py` (13): a rendered scene with an oracle detector (red top, blue trousers, green backpack, parked white car, a missed frame and a false positive). Checks colours, carried bag, durations, keyframe IDs, deterministic IDs and resume equality at three different cut sets.
- `tests/test_perception_stage.py` (2): real FFmpeg decoding through the P06 stream; a crash after batch 1 and a resume produce byte-identical manifests and decode only the remaining 16 frames.
- Full local gate (`python scripts/check.py`): PASS, 834 passed and one pre-existing opt-in skip, with Ruff, Black, the 37-contract schema check, service checks and the production frontend build.
- Engine throughput without the detector: 1,500 frames with 12 objects each in 7.2 s (208 frames/s, 42× real time at 5 FPS), in the backend container.

- Real YOLO11n (`yolo11n.pt` v8.3.0 release, 5,613,764 bytes, SHA-256 `0ebbc80d…644ee1`; Ultralytics 8.4.248, torch 2.16.0+cpu) through the full stage, in a throwaway worker-image container. Clips were made from the two photos bundled with Ultralytics, with an 8-second pan so objects move:
  - `bus.jpg`: two people tracked on all 40 frames without identity changes, the bus tracked as `car` for 8 s, one person leaving at 3 s and another entering at 5 s as the pan moves.
  - `zidane.jpg`: two people on all 40 frames without identity changes, black trousers recognised (0.81, 0.68). Mixed shirt/jacket regions were correctly left unset.
  - CPU speed including decoding: 4.5–8.1 frames/s, about real time at 5 FPS. A camera-day therefore needs a GPU or a smaller delivered resolution to finish well within its duration.

**Configured stage (20 Dec 2026).** `tests/test_perception_factory.py` (12): valid pins; refused paths, suffixes, unpinned versions, placeholders, missing and altered files; altered weights fail before the detector or footage is touched; the captured `cv_device` wins over the deployment value; every manifest upload is fenced; a full run through real FFmpeg decoding. With the real YOLO11n pinned by hash, the factory ran 20 s of CITIC-MTMC HallWide on CPU: 100 CV frames, 75 detections, 3 tracks, 1 event and 2 chunks in 8.6 s.

**Irregular frame timing (21 Dec 2026).** A real `Walk1.mpg` (MPEG-1) failed at perception in the first live run of the [full pipeline](Full_Processing_Pipeline.md). Causes and fix, in the shared P06 CV stream ([details](Video_Preparation.md#decoding-and-validation)): seeking now starts 1 s early and uses presentation times, and short holes skip their slots instead of failing; a hole over `max_gap_seconds` (2 s, a `PerceptionStage` parameter) still fails. ByteTrack already advances by the slot difference, so a skipped slot is a longer prediction step. The stage closes its progress on the frames actually processed, because P10–P14 require processed = total. [`tests/test_cv_stream_irregular.py`](../tests/test_cv_stream_irregular.py) (6) uses generated clips reproducing the `Walk1.mpg` timing (0.28 s first gap, duplicate times, a 0.6 s hole), a regular MPEG-PS clip, a 3 s hole, and shared candidate/CV IDs on `.mpg`. CITIC capture 1 *HallWide* (MP4) gave identical results before and after. The original `Walk1.mpg` was no longer available for a re-run.

**Real footage (20 Dec 2026).** On nine CITIC-MTMC indoor runs with YOLO11n, 84 % of annotated people were found frame by frame: 95–100 % between 4 and 16 m from the camera, falling beyond 20 m. Speed was 8.6–14 frames/s on CPU. See [Perception evaluation](Perception_Evaluation.md).

**Colour accuracy (21 Dec 2026).** On CITIC-MTMC, upper colours were 100 % correct (38/38, coverage 81 %); lower colours 47 % (15/32): blue jeans were never named blue, and on *HallWide* black trousers read grey. A faded-denim rule (low-saturation blue) raised lower accuracy to 73 % (19/26) and cut wrong lower names from 17 to 7, with lower coverage 68 % → 55 %. See [Perception evaluation](Perception_Evaluation.md#colour-accuracy-p17).

**Speed and memory (21 Dec 2026).** On CPU, perception ran at 0.6–2× real time (3–10 frames/s) with 0.7–0.8 GiB peak memory (1.1 GiB with YOLO at 960). Outside the detector, decoding, tracking, colours and P09 cost 38–110 ms per frame. A replay profile showed P08/P09 Python work at 1.4 ms per frame and the rest in FFmpeg, where each batch decoded to the end of the original; with that P06 bug fixed, 31–59 ms per frame, mostly decoding at full resolution. See [Perception evaluation](Perception_Evaluation.md#speed-and-memory-p17).

Not yet verified: detection precision against box annotations, colour accuracy beyond black, grey and blue and at night, GPU speed, and the M2 targets on P05 camera-days with crowds, vehicles, bags and night scenes.
