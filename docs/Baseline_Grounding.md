# R06 baseline temporal grounding (partial)

Owner: Gheith Mahmoud (R06). Code: [`baseline.py`](../backend/src/recallcam_backend/query/grounding/baseline.py) and the evaluation tool [`baseline_eval.py`](../backend/src/recallcam_backend/query/grounding/baseline_eval.py). Tests: [`test_baseline_grounding.py`](../tests/test_baseline_grounding.py). Contract: R01 `GroundedMoment` and the R09 `Grounder` port, unchanged. R07 (Boutheina, [Trained_Grounding.md](Trained_Grounding.md)) returns the same records and uses the same metrics.

R06 is the training-free reference for R07: given a query and a candidate window, it finds the moments where the frames look most like the query.

## Method

1. **Frames.** A `FrameSamples` source gives frame vectors inside the window at `fps` (1 per second by default, as the specification asks). Samples outside the window are ignored.
2. **Similarity curve.** The query is encoded with the text side of the same encoder (P10 SigLIP multilingual), and each frame gets its cosine with the query. The frame and query embedding spaces must match.
3. **Calibration.** When the encoder exposes SigLIP's trained `logit_scale` and `logit_bias`, the cosine becomes a match probability `sigmoid(scale · cos + bias)`; otherwise `(cos + 1) / 2`.
4. **Smoothing.** Centred moving average over `smoothing_seconds` (3 s).
5. **Threshold.** `floor + relative_threshold · (peak − floor)` over the window (0.6). The baseline abstains when the curve is flat or its peak is below `min_peak`.
6. **Moments.** Runs above the threshold, merged across gaps up to `merge_gap_seconds` (2 s), each extended by half a sample step and clipped to the window. Runs shorter than `min_duration` (1 s) are dropped. The best `top_n` (3) by peak score are kept.

`BaselineParams` validates its values and has a stable 8-character fingerprint. Each moment records `model_version = <model>@<revision>+r06/<fingerprint>`, so a measurement can always be traced back to its exact settings.

## Output

`BaselineGrounder.ground(query, candidate, window, chunks=None)` implements the R09 `Grounder` port, like R07's `TrainedGrounder`:

- One `GroundedMoment` per moment, `method = baseline_similarity`. It holds recording times (`t_start`, `t_end`), window-relative offsets, absolute times computed from the window's absolute start, a `ClipReference` citing chunks, the score clamped to [0, 1], and the min-max normalised curve as `saliency`.
- A moment is emitted only if it can be cited. By default the citation uses the candidate's chunks, through R07's `candidate_chunks`; a P06 chunk lookup can be passed as `chunks`.
- Rejected inputs: a window longer than `max_window_seconds` (300 s), a window that does not contain its candidate, and mismatched embedding spaces.

`predict(query, request)` returns the raw `(start, end, score)` moments for evaluation.

## Frame density

P10 indexes one retained frame every 2 s per chunk, which is too sparse for 1 s grounding. R06 therefore decodes and encodes the window's frames on demand through the `FrameSamples` port. An index-backed source can replace it later without changing the grounder.

**Proposal**, to be agreed with Boutheina: on-demand frames at 1 per second for the candidate window only, so the index does not grow.

## Evaluation for R16

```text
python -m recallcam_backend.query.grounding.baseline_eval \
    --uca <UCA json> --videos <folder of <video>.mp4> --out data/evaluation/r06-uca-test.json \
    --revision 8952a4eafcde3cb7ab46b1dd629b33f8784ca9c6 [--padding 30] [--max-window 150] [--limit 50]
```

It runs in the worker image (FFmpeg and the embeddings runtime).

- Each UCA sentence is one query with its annotated span.
- The window is the whole video, or, with `--padding`, the span padded on each side like R05 `grounding_window`. Use the same padding and `--max-window 150` as R07 to compare on the same windows.
- Frames are decoded once per window with FFmpeg, timed from `showinfo` on the recording timeline, and encoded once.
- Queries whose video is missing or whose window is too long are counted, not silently dropped.

The report holds:

- R1@0.3/0.5/0.7, mIoU and mAP@0.5/0.75/avg from the shared [`metrics.py`](../backend/src/recallcam_backend/query/grounding/metrics.py);
- latency per query; the first query of a window includes decoding and encoding;
- R1@0.5 and mIoU by span length: under 5 s, 5 to 15 s, 15 s and more;
- the error analysis of the top moment: `hit` (IoU ≥ 0.5), `abstained`, `wrong_place` (no overlap), `too_long`, `too_short` or `shifted`;
- the setup: model, revision, parameters, fingerprint and windows.

Footage and reports stay under the git-ignored `data/` folder (specification §4).

### SurvQA development questions

```text
python -m recallcam_backend.query.grounding.baseline_eval --survqa \
    --videos <folder of <camera-day id>.mp4> --out data/evaluation/r06-survqa-dev.json \
    --revision 8952a4eafcde3cb7ab46b1dd629b33f8784ca9c6 --max-window 600 [--padding 30]
```

- The queries are the SurvQA development questions answered by moments: answerable Q1 (one moment) and Q4 (all the moments) on a single camera-day, unreviewed questions included. Counts (Q2), summaries (Q3), multi-camera (Q5) and yes/no (Q6) questions are left out.
- The video is the camera-day (`data/camera_days/<id>/<id>.mp4`), and the evidence intervals become spans in seconds from the start of the day.
- A Q4 question has several spans: the metrics match each prediction with its best span, and the error analysis reads the top moment against the span it overlaps most. With `--padding`, the window runs from the first span to the last, padded on each side.
- Without `--padding` the window is the whole day (8 min 54 s for CITIC), so `--max-window` must be above it.

## Status

- 20 December 2026 · Baseline and evaluation tool implemented. 14 tests with fake encoders, including FFmpeg sampling and a full report on a synthetic video. The opt-in real SigLIP check (`RECALLCAM_SIGLIP_TEST=1`, worker image) grounds red and blue segments of a synthetic video from English and French queries. The evaluation tool, run with the pinned SigLIP revision on a synthetic 12 s two-colour video, scored R1@0.7 100 % on its two queries. This only checks the tool works; it is not a quality result.
- 26 December 2026 · **First measurement on real footage: SurvQA development questions on the five CITIC camera-days.** 29 questions (15 with one evidence span, 14 with two or three), by Ali, Boutheina, Ons and Gheith Mahmoud, each checked on the video by its author but **not yet reviewed by a second person**: pilot figures, never validation or test results. SigLIP multilingual at the pinned revision, default parameters (1 frame per second, 3 s smoothing, threshold 0.6), worker container on Gheith Mahmoud's PC (CPU).

  | Windows | R1@0.3 | R1@0.5 | R1@0.7 | mIoU | mAP@0.5 | Hit | Too short | Wrong place | Mean latency |
  | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
  | Whole day (534 s) | 13.8 % | 3.4 % | 3.4 % | 7.3 % | 2.6 % | 1 | 5 | 23 | 14.6 s |
  | Evidence ± 30 s | 24.1 % | 6.9 % | 3.4 % | 17.4 % | 3.4 % | 2 | 14 | 13 | 31.2 s |

  Reading the results:

  - **The curve follows presence, not the question.** On a whole day, the top moment is almost the same for every question of a camera-day (382–390 s on HallWide and HallSeg, 194–196 s on PC), whatever the person, door or direction asked. The two CITIC participants are both dressed in dark colours, and SigLIP frames do not separate "the person dressed all in black" from "the person in the green-print T-shirt", nor "came out of the door" from "went through the door".
  - **Order words are not grounded.** "The last time" or "the first time" (Q1) cannot be read from a similarity curve: gheith-mahmoud-039 and 040 (the last exit, 507–523 s) get a moment at 194–196 s or 480–484 s.
  - **Moments are too short.** Around the evidence, 11 of the 15 one-span questions land in the right place but stop short: the median top moment lasts 4 s against 14 s for the labelled span. The threshold at 0.6 of the window's range keeps only the peak of the passage.
  - **Several spans give nearly whole-day windows.** With several spans, the padded window runs from the first span to the last, so 9 of these 14 questions still miss the place.
  - Latency includes decoding and encoding the window's frames on CPU; the first query of a whole day takes about 86 s.

  Reports: `data/evaluation/r06-survqa-dev-whole.json` and `r06-survqa-dev-pad30.json` (git-ignored).

- 27 December 2026 · **Threshold and smoothing sweep on the same 29 questions.** Frames encoded once, then `relative_threshold` 0.3–0.6 × `smoothing_seconds` 3–45 (a merge gap of 5 s instead of 2 s changes mIoU by at most about 3 points and does not improve the best setting). Same caveats: unreviewed development labels, 29 questions.

  | Setting | Windows | R1@0.3 | R1@0.5 | R1@0.7 | mIoU |
  | --- | --- | --- | --- | --- | --- |
  | Default (0.6, 3 s) | Whole day | 13.8 % | 3.4 % | 3.4 % | 7.3 % |
  | Best (0.4, 15 s) | Whole day | 27.6 % | 24.1 % | 20.7 % | 19.9 % |
  | Chosen without the camera-day it is scored on | Whole day | | 20.7 % | | 16.2 % |
  | Trivial: 15 s at the window centre | Whole day | 6.9 % | 3.4 % | 3.4 % | 4.1 % |
  | Default (0.6, 3 s) | Evidence ± 30 s | 24.1 % | 6.9 % | 3.4 % | 17.4 % |
  | Best (0.4, 15 s) | Evidence ± 30 s | 55.2 % | 51.7 % | 27.6 % | 39.8 % |
  | Trivial: 15 s at the window centre | Evidence ± 30 s | 44.8 % | 41.4 % | 31.0 % | 36.6 % |

  - **Smoothing matters most.** Over 3 s, the curve breaks a passage into its 2–4 s peaks; around 15 s, it covers the 10–20 s passages of CITIC. Beyond 21 s the moments become too long (10 to 12 of 29 at 45 s). The threshold changes little once smoothing is 15 s.
  - **Leave one camera-day out.** Choosing the setting on four camera-days and scoring the fifth picks 0.4 and 15 s four times out of five (0.3 and 9 s when PF is left out). Pooled over the five held-out days: R1@0.5 20.7 % (6 of 29), mIoU 16.2 %. PC stays at 0 %: its questions ask which person went through which door, which whole-frame similarity does not separate.
  - **Padded windows hide the gap.** A window of the evidence ± 30 s is centred on the answer, so 15 s taken at its centre, without looking at the video, already reaches R1@0.5 41.4 %. The tuned baseline adds 10 points there, against 21 points over the trivial guess on whole days. **An R06 or R07 result on padded windows must be read against this trivial reference**, or measured on whole camera-days.
  - The defaults stay at 0.6 and 3 s: the grounding service uses them, and 15 s smoothing would merge events shorter than about 5 s, which CITIC does not have but UCA does. Changing them is to be decided with R07 (Boutheina) and checked on short events first.

  Reports: `data/evaluation/r06-survqa-dev-sweep.json` (both window types) and `r06-survqa-dev-sweep-whole.jsonl` (wider smoothing and leave-one-out), git-ignored.

  Next: compare with R07 on whole camera-days; who and which door need person and track information (P08/P09) rather than whole-frame similarity.
- Not measured: UCA results (the UCF-Crime footage, about 99 GB to download, does not fit on the PC) and the comparison with R07.
- Not integrated: no backend `FrameSamples` reads stored originals yet, and the backend image has no embeddings runtime. Choosing where query and frame encoding run is the same pending decision as for P13 query encoders (Mohamed Elgheith, Boutheina).

## HTTP serving integration

Mohamed Elgheith’s [grounding service](Temporal_Grounding_Service.md) connects the
existing baseline to caller-authorized original frames. The algorithm and R01 output
contract stay unchanged. This supersedes the earlier unimplemented-hosting note for
source implementation; verification and deployment limits are recorded in that guide.
