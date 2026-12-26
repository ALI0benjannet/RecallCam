# P05 footage manifest and camera-days (partial)

Owner: Gheith Mahmoud (P05). Code: [`recallcam_shared.camera_days`](../shared/src/recallcam_shared/camera_days/). Data: [`configs/footage/`](../configs/footage/). Contract: P01 v1.0 [`CameraDayMapping`](../shared/src/recallcam_shared/contracts/preparation.py), unchanged.

Public datasets contain short clips. A **camera-day** concatenates clips of one fixed viewpoint into a 2–8 hour video with a consistent, simulated clock. Its annotations are re-timed onto that clock (specification M1 and 9.1). The same specification and source files always produce the same timeline, annotations and, with the same FFmpeg build, the same video bytes.

**Current state: no camera-day yet.** The tools are ready; the footage has to be downloaded and the clips chosen.

## Files

| File | Content |
| --- | --- |
| [`configs/footage/manifest.json`](../configs/footage/manifest.json) | Dataset terms, and one entry per local source clip: relative path, SHA-256, duration, scene, available annotations. |
| `configs/footage/camera_days/<id>.json` | One camera-day specification: viewpoint, time zone, local start, ordered clips with optional trims, output format. |
| `<output>/<id>/<id>.mp4` | The built video. **Never commit or share it**: UCF-Crime terms forbid redistribution. |
| `<output>/<id>/timeline.json` | Fingerprint, absolute start and end, video SHA-256, clip placement and the P01 `CameraDayMapping` records. |
| `<output>/<id>/annotations.jsonl` | UCA sentences re-timed onto the camera-day, with their source interval. |
| `<output>/<id>/survqa.json` | The camera-day record in the [R15 SurvQA](https://github.com/ALI0benjannet/RecallCam/blob/feat/r15-survqa/docs/SurvQA.md) manifest format, for Ons. |

Keep the footage root and the output folder outside the repository, for example under the Compose `data` volume.

For a bounded optional development sample, see the [MEVID download guide](../configs/footage/mevid-sample/README.md):
50 full-scene clips, five cameras, 4.284 GB. The standalone script supports sequential or
parallel downloads and camera folders. It does not build camera-days, alter this manifest,
approve dataset terms or supply the UCA/UCF-Crime benchmark targets. No video is committed.

## Build a camera-day

Run the commands in the backend container, which has FFmpeg (`docker compose exec backend …`). Paths are as seen inside the container.

1. **Download** UCF-Crime and the [UCA annotations](https://github.com/Xuange923/Surveillance-Video-Understanding) (`UCF Annotation/json/UCFCrime_{Train,Val,Test}.json`). Accept the terms below first.
2. **Record the sources.** This probes each file and stores its path, SHA-256 and duration:
   ```sh
   python -m recallcam_shared.camera_days scan --dataset ucf-crime \
     --footage-root /app/data/footage/ucf-crime --uca /app/data/footage/uca/UCFCrime_Test.json
   ```
   A source is named by its file name (`Abuse043_x264`). If two files share a name in different folders, `scan` lists them and records nothing. `--name-from path` then names sources by their folders and name, joined by `-` (`capture1/HallWide.mp4` becomes `capture1-HallWide`).
3. **Write a specification** in `configs/footage/camera_days/`:
   ```json
   {
     "camera_day_id": "entrance-01", "camera": "entrance",
     "viewpoint": "Fixed camera facing a shop entrance",
     "dataset": "ucf-crime", "timezone": "Africa/Tunis", "start": "2026-03-02T08:00:00",
     "clips": [{"source_id": "Normal_Videos_003_x264"}, {"source_id": "Stealing019_x264", "t_in": 12.0}],
     "output": {"frame_rate": 30, "width": 320, "height": 240}
   }
   ```
   Group clips by scene type so the viewpoint stays plausible. Each clip may appear in only one camera-day, so SurvQA splits stay separate.
4. **Check** every specification against the manifest, without any footage:
   ```sh
   python -m recallcam_shared.camera_days check
   ```
   It reports durations, clips reused across days, unapproved terms and the specification target (5–8 days, ≥ 20 h).
5. **Build**:
   ```sh
   python -m recallcam_shared.camera_days build --spec configs/footage/camera_days/entrance-01.json \
     --footage-root /app/data/footage/ucf-crime --output /app/data/camera_days \
     --uca /app/data/footage/uca/UCFCrime_Test.json
   ```
   `--allow-short` permits development builds under 2 hours; they do not count toward the target.

   For CITIC-MTMC, `--citic-gt DIR` adds presence annotations from the release's ground truth: see [CITIC footage](CITIC_Development_Footage.md#presence-annotations-from-the-ground-truth).

## Timeline rules

- **Simulated clock.** Clips play back to back from the local `start` in the IANA `timezone`, with no inserted gaps. Elapsed seconds are counted in UTC, so a daylight-saving change shifts the wall clock but never the duration. A start time that does not exist locally is rejected.
- **Whole frames.** Each clip is normalized to `output.frame_rate` and to exactly `floor((t_out − t_in) × rate)` frames, scaled and padded to the output size. Clip boundaries therefore fall on frame boundaries, and the built video is checked against the planned frame count and duration.
- **Annotations.** A UCA interval `[s, e)` of a clip placed at `target_start` with trim `t_in` moves to `target_start + s − t_in`. It is clipped to the trimmed part (`clipped: true`) or dropped if it lies outside. Sentences from clips not in the camera-day are ignored.
- **Identity.** One `camera` key per fixed viewpoint, reused by every camera-day of that viewpoint. Dataset-scoped UUIDv5 identifiers derive from the camera key, the source clip and the camera-day ID. They are not application database IDs; importing a camera-day into the app maps its camera key to one camera record.
- **Reproducibility.** `timeline.json` records a fingerprint of the tool version, specification, source checksums and frame counts. A source whose SHA-256 differs from the manifest stops the build.

## Datasets and terms

| Dataset | Licence | Use |
| --- | --- | --- |
| UCF-Crime videos | None stated on the project page | Research use. Ask the authors or the supervisor. Never redistribute. |
| UCA annotations | Apache-2.0 in the README, no LICENSE file | Academic and research purposes only. Keep the notices. Checked 18 December 2026. |
| CITIC-MTMC | CC BY-NC-SA 4.0 | Shared development footage. Non-commercial, attribution, share-alike. |

The UCF-Crime and CITIC rows repeat Ons's reading of 17 December 2026 in the SurvQA guide. `approved_by` stays empty in the manifest until a team member accepts each dataset's terms; SurvQA `freeze` requires that approval.

## Pending and proposals

- **Footage and clip choice.** No UCF-Crime clip is downloaded or recorded yet. Choosing 5–8 scene groups of 2–8 hours each (≥ 20 h) needs the footage and team agreement.
- **CITIC-MTMC.** Five synchronized development camera-days (8 min 54 s, `--allow-short`) are built from a separate manifest in `configs/footage/citic-dev/`: see [CITIC development footage](CITIC_Development_Footage.md). The three captures reuse the same five file names; `scan --name-from path` gives the IDs that manifest uses (`capture1-HallWide`, …).
- **UCF-Crime temporal anomaly annotations.** Only UCA is re-timed so far.
- **Proposal: optional source clock in `CameraDayMapping`.** The P01 contract requires absolute times on the source side, but dataset clips carry no capture time. The tool uses a nominal origin (`1970-01-01T00:00:00Z` plus the source offset). Making `source.t_start_abs` optional is a contract change for Mohamed Elgheith to approve.
- **SurvQA manifest.** The `survqa.json` records are ready for Ons to copy into the R15 manifest once that branch is merged.

## Status

18 December 2026 · [`tests/test_camera_days.py`](../tests/test_camera_days.py) passed (26 tests) in the development backend container with FFmpeg 5.1. Ruff and Black passed. The checks cover:

- manifest and specification validation: unsafe paths, unknown datasets, time zones, offsets;
- frame-exact placement, P01 mappings, the 2–8 hour limit, invalid clip lists and a daylight-saving change;
- UCA retiming with trims, and the SurvQA record;
- the `check` and `scan` commands, and checksum and path-escape protection;
- a real build from two generated clips at different rates and sizes: exact frame count, colour order at the boundary, and a byte-identical second build.

The full local pipeline (`python scripts/check.py`) then passed on Windows with Docker Desktop: 585 tests, 37 contracts, migrations, service checks and cleanup.

20 December 2026 · `scan` refuses duplicate source IDs (two `HallWide.mp4` in different folders, reported by Ali) instead of keeping only the last one, and reports a file name that is not a valid source ID. `--name-from path` reproduces the 15 IDs of the CITIC development manifest. 3 new tests, 29 in all.

No real UCF-Crime clip, UCA file or 2–8 hour camera-day was built.

25 December 2026 · `build --citic-gt` turns the CITIC-MTMC ground truth into presence annotations (`camera_days/citic.py`). [`tests/test_citic_presence.py`](../tests/test_citic_presence.py): 6 tests on generated files (polygon test, joined gaps and dropped short runs, source names, malformed inputs, retiming across concatenated captures). A real rebuild of `citic-dev-pf` gave 6 runs matching the passes checked on the video to about 1 s; see [CITIC footage](CITIC_Development_Footage.md#presence-annotations-from-the-ground-truth). A 24 December attempt to fetch UCF-Crime was stopped at the team's request: the official folder is one 103 GB archive, and the team chose CITIC-MTMC instead.

18 December 2026 integration check: P06 was merged first, then the updated main was merged into P05. The sole conflict was in adjacent Feature_Status rows and was resolved preserving both feature updates and the P08 handoff. The combined `python scripts/check.py` run passed on macOS ARM64 with 616 tests, all 37 contracts, migration/schema checks, frontend production build, service checks and disposable cleanup. The real-footage and live-stage limitations above remain.
