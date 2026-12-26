# MEVID development sample

50 full-scene videos, ten each from school cameras **G419, G420, G421, G423 and G424**.
Source file sizes total **4,284,089,538 bytes (4.284 GB)**, below a strict decimal 5 GB cap.
The nominal duration from filenames is 4 h 9 min 55 s; duration/content have not been
checked with FFprobe or a visual review. This is a custom development subset, not an
official benchmark split or a completed P05 camera-day/SurvQA handoff.

## Download

From the repository root, with Python 3.9+ and no additional packages:

```sh
# One video at a time (the default)
python3 scripts/download_mevid.py

# Or three downloads at a time
python3 scripts/download_mevid.py --workers 3

# Check current sizes and availability without downloading videos
python3 scripts/download_mevid.py --dry-run --workers 3
```

On Windows, use `py -3` instead of `python3`. `--output PATH` chooses another destination;
the default is `data/footage/mevid-sample` under the current directory, ignored by Git.
Files are grouped as `G419/<original filename>.avi`, `G420/...`, and so on. The original
filenames retain the camera ID and recording date/start/end. Their source clock timezone
is not established here; do not assume UTC when registering recordings.

Before any video GET, the script checks all file sizes with HTTP HEAD and refuses a
selection above 5,000,000,000 bytes, more than five cameras or ten videos per camera.
It accepts the official source host and up to 50 distinct URLs. GETs use the preflight
ETag when available and require the expected size. Each file has at most three attempts.
Completed files with matching sizes are skipped; this is a size check, not checksum
verification. Wrong-size existing completed files are refused without overwriting them.

Interrupt with Ctrl+C and rerun the same command. Finished files are skipped; incomplete
`.part` files are **restarted from zero**, not resumed. Only complete, expected-size
downloads are renamed to `.avi`. An error returns a nonzero exit code. Concurrent runs
must use different output directories. Processing outputs/conversions are additional
storage, outside the source-video cap. Nothing uploads, registers or processes footage
automatically; the application needs no restart, migration or `.env` change.

To share without cloning, copy `scripts/download_mevid.py` and this folder's `urls.txt`
beside one another. The script detects a sibling URL list. `--urls PATH` selects a list
explicitly. Keep the attribution below with shared material.

From the extracted standalone kit folder, run `python3 download_mevid.py --workers 3`
(or `py -3 download_mevid.py --workers 3` on Windows).

## Selection and provenance

- [Official MEVID repository](https://github.com/Kitware/MEVID).
- [Original list of supporting full-scene video URLs](https://github.com/Kitware/MEVID/blob/main/mevid-v1-video-URLS.txt).
- `urls.txt` contains the 50 direct links; `videos.csv` records camera, source date/times,
  nominal duration and the S3 object size checked on 26 December 2026. All 50 links and
  sizes were verified with HTTP HEAD without downloading footage.
- Four approximately matching five-minute windows across all five cameras were retained:
  7 March 2018 near 16:55; 11 March near 14:20 and 16:20; 13 March near 16:10. Other clips
  were selected by size to fit the budget. Clips are not all consecutive, starts differ
  by a few seconds, and shared actors/activity have not been verified.
- MEVID's cropped-person train/test archives are separate; this list selects the
  full-scene MEVA footage linked by MEVID.

## Attribution and licence

Source footage: **Multiview Extended Video with Activities (MEVA)**, Kitware Inc. and
the Intelligence Advanced Research Projects Activity (IARPA),
[CC BY 4.0](https://mevadata.org/resources/MEVA-data-license.txt).
MEVID: Daniel Davila et al., *MEVID: Multi-view Extended Videos with Identities for
Video Person Re-Identification*, WACV 2023. Preserve attribution and source links.
This selection changes no footage and includes no person-crop or annotation archive.

No global dataset approval flag or evaluation split is changed. The sample does not
replace the specification's multi-hour camera-day targets.

## Verification

On `feat/p05-mevid-sample-download`, based on main `8dc5e5a`, eight mocked downloader
checks passed: exact manifest counts/size, sequential/parallel camera folders, finished
file skipping, HEAD-only dry run, over-budget refusal before GET, truncated/changed
responses, partial-file restart, invalid URLs and cancellation on pool failure.
Python 3.9 CLI help, Ruff/Black and documentation links passed. The full
`python scripts/check.py` gate passed: **1,719 Python tests, 3 skipped**, 37 schemas,
migrations without drift, container/storage checks, frontend build and cleanup.
Latest main was re-fetched and unchanged. No browser, real footage download, app upload,
indexing, inference or developer-stack restart was performed for these checks.
