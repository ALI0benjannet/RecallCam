# Perception and event evaluation on CITIC-MTMC (P08/P09)

Owner: Ali. Code: [`recallcam_worker.perception_eval`](../worker/src/recallcam_worker/perception_eval/). Tests: [`tests/test_perception_eval.py`](../tests/test_perception_eval.py).

This is the first measurement of [P08 tracking](Perception.md), [P09 events](Events.md) and [P09 selection](Activity_Selection.md) on real surveillance footage with a real detector. It runs the unchanged perception stage on the CITIC-MTMC videos and compares its outputs with the dataset's annotations.

## Dataset

[CITIC-MTMC](https://doi.org/10.5281/zenodo.17512043) (release 2025-11-03, CC BY-NC-SA 4.0) was recorded inside the CITIC research centre. Five synchronized indoor cameras (*HallWide*, *HallSeg*, *PC*, *PF*, *Showroom*) record three captures of 164 to 198 s at 25 FPS. Two people carrying smartphones walk a route from the entrance hall through the passageways and the showroom and back.

The annotations are **floor positions in metres** on the building map for each annotated person and frame. They come from floor waypoints and are interpolated between them, so they can lead or lag the person slightly. There are no image boxes. *HallWide*, *PC* and *PF* have a full calibration (intrinsics and extrinsics) and a visible floor polygon. *HallSeg* has only a homography and *Showroom* no extrinsics, so they are not scored.

Footage stays local under `data/footage/citic-mtmc/`, which git ignores. The release's `paths.csv` and `timesyncs.csv` contain the researchers' e-mail addresses: never commit or share them.

## Method

1. **Line.** A counting line is drawn on the floor in map metres and projected into the image as the job's P07 line. It is placed where the route crosses the camera's view:

   | Camera | Line (map metres) | Image line |
   | --- | --- | --- |
   | HallWide | (24.2, 8.5) → (30.2, 8.5), across the hall | (0.36, 0.56) → (0.86, 0.87) |
   | PC | (7.0, 5.4) → (7.0, 7.2), across the passageway | (0.49, 0.65) → (0.73, 0.74) |
   | PF | (0.0, 8.0) → (1.8, 8.0), across the passageway | (0.49, 0.60) → (0.70, 0.64) |

2. **Run.** The real `PerceptionStage` (P06 CV stream at 5 FPS, P08 ByteTrack, P09 events and selection) runs on each video with YOLO11n. Production chunking applies: 10 s chunks every 8 s. Storage and the database are replaced by local stand-ins.
3. **Ground truth through the same rules.** Annotated positions are sampled on the CV frame grid and kept where the camera sees the floor point. They are projected into the image and fed, one track per person, to the P09 `EventExtractor` with the same camera configuration. Expected crossings therefore use exactly the same segment, direction and hysteresis as predicted ones.
4. **Scores.**
   - **People**: each frame, annotated people are matched greedily to predicted person ground points within 0.1 frame height. Reported: recall, identity switches and tracks per annotated person.
   - **Unmatched predictions**: a predicted person matching nobody can be a false detection or an unannotated person, so these are counted separately, not as errors.
   - **Events**: entry/exit counts, and matches of the same type within 2 s. The count error is |predicted − true| / true, the M2 metric.
   - **Selection**: chunks where an annotated person moves should receive VLM frames. Chunks without annotated people are reported with their static share.

```sh
python -m recallcam_worker.perception_eval citic --root data/footage/citic-mtmc --capture 1 \
  --camera HallWide --line 24.2,8.5,30.2,8.5 --weights yolo11n.pt --output out/c1-HallWide
python -m recallcam_worker.perception_eval summarize out/*/report.json
```

Run it in the worker image, which has Ultralytics and OpenCV. Mount the repository, the footage and the weights read-only, and disable networking (`YOLO_OFFLINE=true`).

## Results

20 December 2026. YOLO11n (`yolo11n.pt` v8.3.0, SHA-256 `0ebbc80d…644ee1`), Ultralytics 8.4.248 on CPU in the worker image, networking disabled. Nine runs: three captures × *HallWide*, *PC*, *PF*, 8,016 CV frames (26.7 min of footage) in 12.1 min.

| Measure | Result |
| --- | --- |
| **Entry/exit count error (M2)** | **0 %**: 36 true crossings, 36 predicted, every run exact |
| Crossings matched within 2 s | 36 of 36. Time offsets −0.8 to +0.8 s, 29 of them within 0.4 s |
| Annotated-person recall (per frame) | 84.0 % overall: *HallWide* 86–97 %, *PF* 89–90 %, *PC* 71–86 % |
| Identity switches | 32 for 18 person-captures. A person seen across a camera is typically split into 2–4 tracks |
| Chunks with annotated movement that got VLM frames | 95.9 % (94 of 98) |
| Chunks without annotated people kept `static` | 90.5 % |
| VLM keyframes | 396 of 999 candidates (40 %) |
| Speed (decode + YOLO11n + P08/P09, CPU) | 8.6–14.0 frames/s, faster than real time at 5 FPS |

**Recall by distance from the camera** (all captures):

| Distance | *HallWide* | *PC* | *PF* |
| --- | --- | --- | --- |
| 0–4 m | 70 % | 76 % | 57 % |
| 4–16 m | 95–98 % | 99–100 % | 95–100 % |
| 16–20 m | | 88 % | |
| 20–24 m | | 38 % | |
| 24–28 m | | 0 % | |

Findings:

- **Counting is reliable where the line is placed in the 4–16 m band.** Every true crossing was found at the right second, with no extra crossing. The line hysteresis absorbed ID switches: a switch away from the line never creates a crossing.
- **Missed detections come from distance.** Beyond about 20 m (the far end of *PC*, which looks into the hall) people are under 30 pixels tall after YOLO's 640-pixel resize. Close to the camera, people are cut by the frame edge and the box's bottom is no longer the feet. All four movement chunks without VLM frames are such cases: a person only at the far end of *PC* or *PF*. Remedies to evaluate: a larger `image_size` (e.g. 960 or 1280) or a larger model on GPU, and lines placed in the reliable band (a P07 guidance note).
- **Unmatched predictions are real people.** In capture 1 of *HallWide* every unmatched track was checked on the image. They were people at the lower-left edge outside the annotated floor area, or near the far door where interpolated positions lag. No false detection was found there.
- **Identity is not stable across a long passage.** Tracks split when a person is small or occluded, typically 2–3 tracks per pass. Counts and events are unaffected, but "how long did this person stay" answers would need re-identification (P13/R08 scope).
- **P06 edge case, fixed.** *PC* of capture 3 has an audio track 18 ms longer than its video. P06 used to plan a last CV frame from the container duration, then failed with "damaged or irregular frame timing". The first run here therefore used a copy without audio (`-an -c:v copy`, through `--video`). Gheith Mahmoud fixed it in [PR #43](https://github.com/ALI0benjannet/RecallCam/pull/43): frames now stop at the video stream's end. On 21 Dec 2026 capture 3 *PC* ran from the original file with its audio. Results were identical to the copy: 819 frames, recall 71.0 % (411/579), 56 unmatched, 5 identity switches, count error 0 %, activity recall 92.3 %, 51/102 VLM frames. The copy is no longer needed; `--video` stays for other local files.

## Colour accuracy (P17)

21 December 2026, same nine runs and settings, re-run with the colour score; every other measure above was reproduced exactly. P08 names an upper and a lower colour per person track ([method](Perception.md#attributes-and-association)). Each track is assigned to the annotated person it was matched to in most frames (at least 5); shorter fragments are left out. The clothing was read on *HallWide* crops of each capture; the same two people appear in all three, with swapped IDs in capture 3:

| Person | Upper accepted | Lower accepted |
| --- | --- | --- |
| All in black | black | black |
| Dark charcoal T-shirt with a green print, blue jeans | black or grey | blue |

*Accuracy* is over tracks that named a colour; *coverage* is the share that named one (an unset colour is allowed by P01 and is not an error).

| Region | Accuracy | Coverage | Confusions |
| --- | --- | --- | --- |
| **Upper** | **100 %** (38/38) | 81 % of 47 tracks | none; the T-shirt read black 17 times, grey 3 |
| **Lower** | **47 %** (15/32) | 68 % of 47 tracks | black trousers → grey 6 of 21; **jeans → grey 8, black 3, never blue** |

By camera, lower colour: *HallWide* 0 of 16 correct, every one read grey or black; *PC* and *PF* 15 of 16 correct, but the jeans were mostly left unset there.

Findings:

- **Upper colours are reliable** on this footage, also for the dark T-shirt.
- **Lower colours are not.** Blue jeans were never named blue. On *HallWide*, under bright overhead light with a reflective floor, black trousers and jeans both read grey. A "blue trousers" or "black trousers" question would miss these people.
- **Unset is the safer failure.** Where the camera is further and the light softer (*PC*, *PF*), the jeans mostly stayed unset instead of being named wrongly.

**Faded denim rule (21 Dec 2026).** Lower-body pixels of the jeans had a clear blue hue (205–223°) at saturation 0.05–0.25, which the achromatic rule named grey or black; black trousers and the charcoal T-shirt stayed under 0.08. `name_colour` now names blue a pixel with hue 195–250°, saturation 0.08–0.30 and value 0.20–0.70. Same nine runs:

| Region | Before | After |
| --- | --- | --- |
| Upper | 100 % (38/38), coverage 81 % | 100 % (36/36), coverage 77 % |
| **Lower** | 47 % (15/32), coverage 68 % | **73 % (19/26)**, coverage 55 % |
| Lower names that were wrong | 17 | **7** |
| Jeans named blue | 0 | 4 (black 3, grey 0, the rest unset) |

The rule trades coverage for correctness: votes split between blue and grey now leave more colours unset instead of naming them wrongly. One HallWide upper colour (the T-shirt, capture 1) became unset. Black trousers under the bright HallWide light still read grey 4 times: the lower region also samples the floor between the legs, and overexposed black is light grey in HSV. That needs a different remedy (a leg-only mask or exposure-relative naming), not a threshold.

**Overfitting risk.** The band was chosen from two people on one site. Near-neutral greys (saturation below 0.08) keep their names in `tests/test_colours.py`, but a cool camera white balance could still turn a grey garment blue. Re-check on P05 camera-days with other clothing and lighting before relying on blue/grey distinctions.

## Speed and memory (P17)

21 December 2026. `citic` now writes a `performance` block: real-time factor (video seconds per wall second), frames/s, detector time per frame (`TimedDetector`), the rest per frame (decoding, tracking, colours, P09 events/selection, manifests) and the peak RSS of the Python process. P17 attempt records measure committed progress per stage; this splits where the time goes. FFmpeg's memory is not reported: it is forked from the worker, so `RUSAGE_CHILDREN` only repeats the parent's peak.

Capture 1, YOLO11n, CPU (12 visible CPUs, 8 Torch threads), each setting run twice in opposite orders. The host was already about 40 % busy with the running application containers, so wall times varied by up to ±40 % between runs; accuracy was identical in both runs (the pipeline is deterministic).

| Setting | Camera | Real-time factor | Detector ms/frame | Other ms/frame | Peak RSS | Person recall |
| --- | --- | --- | --- | --- | --- | --- |
| Default (original size, YOLO 640) | *HallWide* 1280×720 | 0.9–1.3× | 96–169 | 57–67 | 0.75 GiB | 96.7 % |
| | *PC* 1920×1080 | 0.9–1.0× | 92–112 | 102–109 | 0.80 GiB | 86.1 % |
| `--scale-width 960` | *HallWide* | 1.5–1.6× | 80–90 | 43–44 | 0.71 GiB | 96.7 % |
| | *PC* | 1.3–1.8× | 57–82 | 56–75 | 0.70 GiB | **83.0 %** |
| `--scale-width 640` | *HallWide* | 1.1–1.8× | 76–122 | 38–56 | 0.69 GiB | 96.7 % |
| | *PC* | 1.1–2.0× | 51–117 | 52–70 | 0.70 GiB | **83.0 %** |
| `--image-size 960` | *HallWide* | 0.7× | 217–226 | 59–63 | 1.05 GiB | 96.7 % (identity switches 4 → 2) |
| | *PC* | 0.6–1.1× | 118–239 | 57–110 | 1.12 GiB | **87.7 %** |

Entry/exit count error stayed 0 % in every run, and colour scores did not change.

Findings:

- **The specification target is far.** Ingestion must reach ≥ 10× real time without VLM captioning on the reference machine, i.e. about 50 CV frames/s at 5 FPS. This CPU gives 3–10 frames/s (0.6–2× real time).
- **The detector is not the only cost.** Outside YOLO, decoding, tracking, colours and P09 take 38–110 ms per frame, the most at full 1920×1080. Even with an instant detector that caps this CPU at about 2–5× real time. A GPU detector alone will not reach 10×; decoding at a delivered width and lighter per-frame Python work must be measured with it.
- **Smaller delivered frames are faster but lose far people.** `--scale-width 640/960` cut the non-detector time and, on *PC*, recall from 86.1 % to 83.0 %: the far end of the corridor loses its last pixels. *HallWide*, where people are close, did not change.
- **YOLO at 960 finds more far people at a cost.** *PC* recall rose to 87.7 % and *HallWide* identity switches fell from 4 to 2, for about 2× detector time and +0.3 GiB of memory.
- **Most of the non-detector time was a P06 bug, now fixed.** A profile with recorded YOLO detections replayed (no detector cost) showed P08/P09 Python work at 1.4 ms per frame; the rest was waiting on FFmpeg. Each batch passed its duration as an output option (`-t` after `-i`). The select filter emits nothing after the batch, so that limit never fired and every batch decoded the rest of the original. On capture 1 *PC* the CV stream took 47.7 s in 150-frame batches against 14.8 s in one; with the duration as an input option, 19.3 s. Candidate-frame extraction had the same pattern (17.5 s → 12.4 s in 2 batches). The cost grows with the video length, so a camera-day was affected far more. After the fix, same runs: non-detector time *PC* 102–109 → **59 ms/frame**, *HallWide* 57–67 → **31 ms/frame**; real-time factor *PC* 1.27×, *HallWide* 1.85× (detector times remained noisy). Accuracy, events, colours and VLM frames were identical. [`tests/test_ffmpeg_batch_bounds.py`](../tests/test_ffmpeg_batch_bounds.py) fails on the old command.
- **Defaults stay unchanged** (original size, YOLO 640). Which trade-off to adopt depends on the reference GPU: re-run this table there (`--device cuda`) before choosing `scale_width` or `image_size`.

## Limits

- **Small sample.** Each line sees about four crossings per capture. The count error is exact on this footage but has wide uncertainty: these runs cannot show an error below a few percent.
- **No box annotations.** Detection precision is not measured. Unmatched predictions were checked visually instead.
- **Speed on a shared CPU.** Wall times were measured on a busy development machine (±40 % between runs) and only on capture 1. No GPU, and no reference-machine measurement.
- **Colours: two people, two outfits.** The colour score covers black, grey and blue only, on 47 tracks of the same two people. Other colours, lighting and night scenes are not measured.
- **Indoor, well lit, two people.** These clips have no crowds, vehicles, bags or night scenes. The M2 targets must still be measured on P05 camera-days.
- **Development use.** The licence is non-commercial with share-alike. `approved_by` for CITIC-MTMC is still empty in the P05 and SurvQA manifests.

## Verification

`tests/test_perception_eval.py` (13): colour scoring per track (person assignment, short fragments, accuracy, coverage, frame weighting, confusion), the capture 3 clothing swap and summed colour reports, plus MOT15 parsing, projection and visible floor, CV-grid sampling, oracle events through the P09 line rules, frame matching with identity switches, event matching, selection scores, report summary, and the real stage on an FFmpeg clip. Full local gate after the change (`python scripts/check.py`): PASS, 1038 passed, one pre-existing opt-in skip.
