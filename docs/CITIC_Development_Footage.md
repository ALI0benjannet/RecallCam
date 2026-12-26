# CITIC-MTMC development camera-days and SurvQA pilot

Owner: Ali. Uses the [P05 camera-day tool](Camera_Days.md) (Gheith Mahmoud) unchanged and the [SurvQA format](SurvQA.md) (Ons Alouini). Files: [`configs/footage/citic-dev/`](../configs/footage/citic-dev/) and [`questions/ali.csv`](../configs/evaluation/survqa/questions/ali.csv). Test: [`tests/test_citic_dev_footage.py`](../tests/test_citic_dev_footage.py).

The team develops on [CITIC-MTMC](Perception_Evaluation.md#dataset): five synchronized indoor cameras, three captures of about three minutes. These are **development camera-days**: 8 min 54 s each, so they do not count toward the SurvQA target of 2–8 hour days and at least 20 hours. They let the whole system and the SurvQA guide be tried on real footage now, including multi-camera questions.

## Camera-days

| ID | Camera | View |
| --- | --- | --- |
| `citic-dev-hallwide` | `citic-hallwide` | Entrance hall, wide view from above the glass doors |
| `citic-dev-hallseg` | `citic-hallseg` | Entrance hall, glass entrance doors |
| `citic-dev-pc` | `citic-pc` | Long passageway towards the hall |
| `citic-dev-pf` | `citic-pf` | Short passageway at the far end of the building |
| `citic-dev-showroom` | `citic-showroom` | Showroom |

- **Clock.** Every day starts at 22:00:00 Europe/Madrid on 6 October 2021, the recording date shown on the footage. Captures 1, 2 and 3 play back to back: 22:00:00, 22:02:52.72 and 22:06:10.36, ending at 22:08:54.12.
- **Synchronization.** Each capture is trimmed to the frames shared by all five cameras (4318, 4941 and 4094 frames at 25 FPS; *PC* has one extra frame). The same local time therefore shows the same instant on every camera, as in the recording.
- **Output.** 25 FPS, 1280 × 720 (*HallSeg* 720 × 576), CRF 20.
- **Capture boundaries** are cuts between separate sessions: people can disappear or appear between 22:02:52 and 22:02:53, and between 22:06:10 and 22:06:11.

### Build

Extract the release to `data/footage/citic-mtmc/` (git-ignored). Then, in a container with FFmpeg and the repository at `/src`:

```sh
python -m recallcam_shared.camera_days --manifest configs/footage/citic-dev/manifest.json build \
  --spec configs/footage/citic-dev/camera_days/citic-dev-hallwide.json \
  --footage-root data/footage/citic-mtmc --output data/camera_days --allow-short
```

A build checks each source against the SHA-256 in the manifest. Built videos stay under `data/camera_days/`, which git ignores.

### Presence annotations from the ground truth

The release's `capture<n>_gt.mot.txt` gives each participant's floor position at 25 frames per second, and `map_config/Node<Camera>.json` gives the floor area each camera sees (`visibility_polygon`). Extract both next to the videos (not `paths.csv` or `timesyncs.csv`, which hold the researchers' e-mail addresses) and add `--citic-gt data/footage/citic-mtmc` to `build`. `annotations.jsonl` then holds one row per run of a participant inside the camera's area, retimed onto the camera-day like UCA sentences (`dataset: citic-mtmc-gt`):

```json
{"camera_day_id": "citic-dev-pf", "source_id": "capture1-PF", "t_start_abs": "2021-10-06T22:01:00.400000+02:00", "t_end_abs": "2021-10-06T22:01:25.240000+02:00", "text": "Ground truth: participant 1 of capture1 is in the PF camera's visible floor area.", ...}
```

- Absences under 1 s join two runs; runs under 0.5 s are dropped. Code: [`camera_days/citic.py`](../shared/src/recallcam_shared/camera_days/citic.py).
- **Participant numbers hold within one capture only.** On *PF*, participant 1 is the person dressed all in black in captures 1 and 2, but the person with the green print in capture 3.
- Positions come from floor waypoints and are interpolated between them, so a run can be about a second off; occlusions and a person standing at the edge of the view are not modelled. Use the runs to find and check passes, not as frame-exact boxes.
- **A track ends when the participant stops walking, not when they leave the view.** In every capture, both tracks end with the participant inside the *HallSeg* and *HallWide* areas. The first person back then waits there for the other. They are still visible, at the back right edge of *HallSeg* and the left edge of *HallWide*, but have no run:

  | Capture | Track ends | Capture ends | Visible on the video (checked 26 Dec 2026, 1-2 frames per second) |
  |---|---|---|---|
  | 1 (person in black) | 22:02:20 | 22:02:52 | until the end of the capture |
  | 2 (person in black) | 22:05:40 | 22:06:10 | until the end of the capture |
  | 3 (person in the green-print T-shirt) | 22:08:42 | 22:08:54 | until about 22:08:45 on *HallSeg* |

  The second person's track ends about 1 s before the capture. So on the two hall cameras, "nobody is in view" cannot be read from missing runs at the end of a capture. Runs are not extended to the capture end, because capture 3 shows the person can leave the view first. SurvQA questions gheith-mahmoud-052 and 054 rely on the capture 2 wait and say so in their notes.
- **Checked on 25 December 2026** on *PF*: a rebuild with `--citic-gt` gave 6 runs, all within about 1 s of the passes checked on the video for the SurvQA pilot, except the start of the person in black in capture 2 (3 s late). The rebuilt video is byte-identical to the one built without annotations.


**Why a separate manifest (for Gheith Mahmoud).** `scan` names a source by its file stem, and the three CITIC captures reuse the same five names (`capture1/HallWide.mp4`, `capture2/HallWide.mp4`, …). Here sources are named `capture<N>-<Camera>`. The specs sit outside `configs/footage/camera_days/`, so `check` and the footage target are unaffected. `scan` now refuses such duplicates, and `scan --name-from path` gives exactly these IDs, so CITIC can join the main manifest if the team wants. Checked on 21 Dec 2026 on the real files: same 15 IDs, paths and SHA-256. Two fields differ and should be kept from this manifest if CITIC moves: `scan` records the container duration (+80 ms on the three *PC* files, because of their audio) instead of frame count ÷ 25, and it leaves `annotations` empty.

## SurvQA pilot questions

Ten questions in `questions/ali.csv`, over `citic-dev-hallwide`, `-pc`, `-pf` and `-showroom`:

| Type | Questions |
| --- | --- |
| Q1 moment | 3, one unanswerable (a red backpack: nobody carries a bag) |
| Q2 count | 1: returns into the hall (6) |
| Q3 summary | 1, in French |
| Q4 all moments | 2, one unanswerable (the showroom before its first passage) |
| Q5 across cameras | 1: hall → long passageway → far passageway → showroom |
| Q6 yes or no | 2: one yes, one no with its proving moment |

That is 6 English, 4 French, 2 unanswerable (20 %), 6 single-hop and 4 multi-hop.

**How the labels were made.** Every interval was read on 1-second contact sheets of the source videos, labelled with the camera-day clock, and then checked on the built camera-days at its start, middle and end. The dataset's floor positions helped locate people but were never used as answers. They miss the showroom (no extrinsic calibration), and in capture 3 their person IDs are swapped relative to captures 1–2. People are therefore described by clothing only: one dressed all in black, one in a dark T-shirt with a green print and jeans.

What the footage shows: the same two people walk from the hall through the long passageway to the far passageway and the showroom, then back, once per capture. In capture 3 they cross the hall together. *PC* and *PF* change exposure abruptly (one white frame) when someone appears, and people sometimes wait at the lower-left edge of *HallWide*. Both matter for captions and counts.

`python -m recallcam_backend.query.evaluation.survqa check`: 10 valid questions, 0 problems. The questions now wait for Ons's `assign` and a colleague's blind review.

## Pending

- **Licence approval.** `approved_by` for CITIC-MTMC is empty in both manifests. A team member must accept CC BY-NC-SA 4.0 (non-commercial, attribution, share-alike) before `freeze`.
- **Splits.** Decided (Ons, 20 Dec 2026): the days are marked `development` and have no split. `citic-dev-hallseg` joined the SurvQA manifest on 22 Dec 2026 for Ons's 10 questions, checked on the video (`check`: 20 valid questions, 0 problems).
- **Review.** The labels are verified only by their author until reviewed.

Verification: `tests/test_citic_dev_footage.py` (4) plans the committed specs with the P05 tool, checks synchronization, one camera-day per source and the SurvQA records; `tests/test_survqa.py` validates the committed questions. Full local gate: PASS, 1038 passed.
