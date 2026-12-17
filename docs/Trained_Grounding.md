# R07 trained temporal grounding (in progress)

Owner: Boutheina (R07). Code: [`query/grounding/`](../backend/src/recallcam_backend/query/grounding/). Contract: R01 [`GroundedMoment`](Query_Contracts.md), identical to the R06 baseline (Gheith Mahmoud). Requirements: [specification M5](RecallCam_Cahier_des_Charges.md#m5--temporal-grounding-moment-retrieval).

## Targets (specification M5)

| Benchmark | Metric | Minimum | Target |
| --- | --- | --- | --- |
| QVHighlights val | R1@0.5 | ≥ 55 % | ≥ 60 % |
| Charades-STA test | R1@0.5 | ≥ 50 % | ≥ 58 % |
| UCA grounding | R1@0.3/0.5/0.7, mIoU | reported before and after fine-tuning | — |

Published results put QD-DETR around 62.9 % R1@0.5 on QVHighlights val and about 57 % on Charades-STA with SlowFast+CLIP features, above both minimums. These are literature figures, not RecallCam results.

## Model and tooling

- **Library:** [Lighthouse](https://github.com/line/lighthouse) (Apache 2.0). It reproduces Moment-DETR, QD-DETR, CG-DETR, TR-DETR and UVCOM on QVHighlights and Charades-STA, distributes pre-extracted features (no video download) and offers inference on arbitrary videos up to 150 s, matching the 30–150 s windows of M5. The original QD-DETR repository needs Python 3.7 and its feature link has expired.
- **Primary model:** QD-DETR with `clip_slowfast` features. CG-DETR is the alternative if QD-DETR misses a target.
- **Compute:** Google Colab or Kaggle GPU. Lighthouse was tested with Python 3.9, CUDA 11.8 and PyTorch 2.1; the notebook environment may need adjusting. Record the actual GPU, versions, seeds and training time with every result.
- **Licences:** datasets and features stay out of the repository and are never uploaded to public storage (specification §4). Only metrics, configurations and small result files are committed.

## Protocol

1. Train on QVHighlights train, select the checkpoint on val, report val R1@0.3/0.5/0.7, mAP@0.5/0.75 and mAP_avg from the library's official evaluator. Run three seeds and report mean ± std.
2. Train and evaluate on Charades-STA (train/test split, 12,408/3,720 pairs) the same way.
3. **UCA zero-shot:** run the QVHighlights model on the UCA test split windows and compute metrics with [`metrics.py`](../backend/src/recallcam_backend/query/grounding/metrics.py).
4. **UCA fine-tuning:** fine-tune on the UCA train split, re-evaluate the same test split, and report the domain drop and recovery.
5. **Baseline comparison:** run R06 and R07 on the same UCA windows and queries with the same metrics, and report both, including latency per window.
6. Feed the results to R16 (evaluation report).

## Application integration

- `TrainedGrounder` calls any `MomentPredictor` (`predict(GroundingRequest) -> MomentPrediction`) and converts its relative windows into `GroundedMoment` records: windows are clamped to the clip, scores to [0, 1], tiny windows (< 0.5 s) dropped, overlapping windows removed (NMS IoU 0.7), the top 3 kept, saliency min-max normalized.
- Windows come from R05 `grounding_window()` and must not exceed the model limit (150 s).
- A moment is emitted only if it can be cited: by default the candidate's chunks when the moment overlaps the candidate. A P06 chunk-boundary lookup (Gheith Mahmoud) will cite padded regions precisely.
- Where the model runs (backend process or separate HTTP service) is to be agreed with Mohamed Elgheith; CLIP-only features are the CPU-friendly inference option.

## Status

- 17 December 2026 · Metrics and adapter implemented; `tests/test_grounding.py` passed (13 tests: hand-computed metric cases and a fake predictor), outside Docker. Ruff and Black passed.
- Not started: Colab training, benchmark results, UCA data preparation, the real `MomentPredictor`, the comparison with R06. No benchmark number is claimed.
