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

## Results

### QVHighlights val — QD-DETR, `clip_slowfast`, three seeds

| Metric | Seed 2023 | Seed 2024 | Seed 2025 | Mean ± std | Specification |
| --- | --- | --- | --- | --- | --- |
| R1@0.5 | 61.68 % | 62.00 % | 62.13 % | **61.94 ± 0.23 %** | ≥ 55 % minimum, ≥ 60 % target: **met** |
| R1@0.7 | 47.16 % | 46.58 % | 46.19 % | 46.64 ± 0.49 % | — |
| mAP@0.5 | 61.98 % | 62.44 % | 62.24 % | 62.22 ± 0.23 % | — |
| mAP@0.75 | 42.06 % | 41.38 % | 40.79 % | 41.41 ± 0.64 % | — |
| mAP (0.5:0.95) | 41.09 % | 41.00 % | 40.29 % | 40.79 ± 0.44 % | — |
| Best epoch | 84 | 73 | 55 | — | — |

The standard deviation is the sample standard deviation over the three seeds. Seed 2023 also gave highlight mAP / HIT@1 (≥ Very Good) of 38.58 % / 60.26 %.

- Official Lighthouse evaluator (`training/evaluate.py --split val`), 1,550 validation queries, scores before NMS, each seed's `best.ckpt`. Seed 2023 was evaluated on 17 December 2026; seeds 2024 and 2025 on 19 December 2026.
- Lighthouse selects `best.ckpt` on validation MR mAP, so validation is also the selection set. QVHighlights test labels are hidden (Codalab submission); a test-server score is not available yet.
- **Runs were not identical in length.** Seed 2023 used the default 200-epoch configuration; seeds 2024 and 2025 used 100 epochs with evaluation every 2 epochs and 2 data workers, to fit a free Colab session. Every run stopped when the session disconnected, after at least its best epoch (84, 73 and 55). The best checkpoints were kept on Google Drive. The three results stay within 0.45 points on R1@0.5.
- Environment: Google Colab, NVIDIA T4, Python 3.13, PyTorch 2.14.1 (CUDA 13.0), NumPy 1.26.4, Lighthouse `main` cloned on 17 and 19 December 2026. Lighthouse pins `numpy<=1.23.5`, which has no wheel for this Python, so it was installed with `--no-deps` plus the training dependencies only (`numpy<2`, easydict, ftfy, einops, fvcore, `transformers<=4.51.3`, OpenAI CLIP). About 77–88 s per epoch including validation. Seeds 2024 and 2025 were evaluated from CPU copies of their checkpoints (`map_location="cpu"`), with the device set to the session's GPU or CPU.
- Each seed writes to its own results folder (`results_seed2024`, `results_seed2025`), because rerunning `training/train.py` without `--resume` deletes its results folder.

### Charades-STA test — QD-DETR, `clip_slowfast`, seed 2023

| Metric | Result | Specification |
| --- | --- | --- |
| R1@0.5 | **57.39 %** | ≥ 50 % minimum: **met**; ≥ 58 % target: missed by 0.61 points |
| R1@0.7 | 34.14 % | — |
| mAP@0.5 | 67.67 % | — |
| mAP@0.75 | 32.68 % | — |
| mAP (0.5:0.95) | 35.89 % | — |

- 17 December 2026 · official Lighthouse evaluator over the 3,720 test pairs, scores before NMS, checkpoint `best.ckpt` from **epoch 31**.
- Charades-STA has no separate validation split in Lighthouse: the test file is used for checkpoint selection, as is common for this benchmark. The score is therefore optimistic compared with a held-out selection.
- Training used the Lighthouse Charades configuration (`lr` 0.0002, `lr_drop` 40) limited to 60 epochs, evaluation every 2 epochs and 2 data workers, to fit a free Colab session. The session disconnected after about 70 minutes; the best checkpoint was on Google Drive. One seed only.
- Training ran on the T4 GPU. The evaluation ran on CPU, because the reconnected session had no GPU: the checkpoint was reloaded with `map_location="cpu"` into a copy (`evaluate.py` loads checkpoints without a device mapping), and `device` was set to `cpu` in `configs/base.yml`. Same weights and data; about 2 minutes.

## Application integration

- `TrainedGrounder` calls any `MomentPredictor` (`predict(GroundingRequest) -> MomentPrediction`) and converts its relative windows into `GroundedMoment` records: windows are clamped to the clip, scores to [0, 1], tiny windows (< 0.5 s) dropped, overlapping windows removed (NMS IoU 0.7), the top 3 kept, saliency min-max normalized.
- Windows come from R05 `grounding_window()` and must not exceed the model limit (150 s).
- A moment is emitted only if it can be cited: by default the candidate's chunks when the moment overlaps the candidate. A P06 chunk-boundary lookup (Gheith Mahmoud) will cite padded regions precisely.
- Where the model runs (backend process or separate HTTP service) is to be agreed with Mohamed Elgheith; CLIP-only features are the CPU-friendly inference option.

## Status

- 17 December 2026 · Metrics and adapter implemented; `tests/test_grounding.py` passed (13 tests: hand-computed metric cases and a fake predictor), outside Docker. Ruff and Black passed.
- 17 December 2026 · QVHighlights val R1@0.5 61.68 % and Charades-STA test R1@0.5 57.39 % (QD-DETR, one seed each).
- 19 December 2026 · QVHighlights val over three seeds: R1@0.5 61.94 ± 0.23 %, see [Results](#results).
- Not started: extra Charades-STA seeds and a longer run toward the 58 % target, UCA data preparation, the real `MomentPredictor`, the comparison with R06.
