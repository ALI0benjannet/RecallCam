# Camera lines and zones (P07)

Owner: Ali. Status: verified on 17 December 2026 (see [Verification](#verification)). Perception (P09) does not consume the geometry yet.

Administrators mark direction-aware entrance lines and polygon zones on a reference frame of each camera. Every save creates an immutable version. A processing request captures the camera's latest version in its job snapshot, so later edits never change a queued or running job.

## Data and contract

Stored geometry uses the P01 records from [`contracts/perception.py`](../shared/src/recallcam_shared/contracts/perception.py) unchanged: `CameraLine`, `CameraZone` and `CameraConfiguration`. [`contracts/camera_configuration.py`](../shared/src/recallcam_shared/contracts/camera_configuration.py) adds the editor's input rules, the application read model and the shared geometry helpers.

- Coordinates are normalized to the reference frame: `x` left→right and `y` top→bottom, both 0–1. They remain valid for any resolution of the same fixed viewpoint. Save a new version when a camera is moved or re-aimed.
- Line and zone identifiers are UUIDs, kept across versions so events can refer to the same item.
- Editor rules on top of P01: lines at least 0.02 long, zones with no crossing edges and a non-negligible area, at most 32 points per zone, at most 20 lines and 20 zones, unique names (case-insensitive) and identifiers.
- `reference_frame_id`: P06 does not produce frame records yet, so the reference frame is the recording thumbnail (at most 480×270), identified deterministically from the recording by `reference_frame_id(video_id)`. Replace this with a P06 frame once available; stored coordinates do not change.

### Line direction (`entry_direction`)

P01 names the sides of a line *negative* and *positive*. P07 defines them as follows. Take the cross product of `end − start` and `point − start` in image coordinates. A positive value is the **positive** side, which is on the right when walking from `start` to `end` as drawn on screen (y grows downward). With `negative_to_positive`, a track crossing into the positive side is an **entry** and the reverse crossing is an **exit**. The editor draws an **IN** arrow towards the entry side and **Flip** switches the direction.

Producers and consumers must use `line_side`, `crossing` and `point_in_zone` from the contract module rather than reimplementing this convention. `crossing` only counts movement that passes through the segment itself.

### Table `camera_configurations` (migration 0006)

Immutable rows with `camera_id`, `version` (unique per camera), `geometry` (`{"lines": [...], "zones": [...]}` in P01 form), `reference_frame_id`, `reference_video_id` (set to null if that recording is deleted), reference width/height, optional `note`, `created_by`, `created_at` and `schema_version`/`producer_version`.

## API

| Method and path | Permission | Purpose |
| --- | --- | --- |
| `GET /api/cameras/{id}/configuration` | `footage:read` | `{"current": …}`: the latest version or `null`, with a short-lived reference thumbnail link. |
| `GET /api/cameras/{id}/configurations` | `footage:read` | Version history, newest first. |
| `POST /api/cameras/{id}/configurations` | `cameras:manage` | Save a new version from `base_version`, `reference_video_id`, `lines`, `zones` and an optional `note`. |

Saving returns 409 when `base_version` is not the latest version (a concurrent edit) or the camera is archived, and 422 when the reference recording belongs to another camera or is not ready. Each save is audited as `camera.configuration_created`.

`POST /api/videos/{id}/process` (P02) now adds the camera's latest version to the job snapshot as `camera_configuration`, the record P03 validates at admission. Without a saved version, "camera configuration revision" remains in the snapshot's `pending` list. An administrator can save a version with no lines or zones to confirm that a camera needs none.

## Editor

`/cameras/{id}/geometry`, linked from the camera directory for every role. Administrators choose a reference recording, then use **Add line** (two clicks) and **Add zone** (click corners, then the first point, double-click or Enter). Points can be dragged, or focused and moved with the arrow keys (Shift for larger steps). Backspace removes the last pending point and Esc cancels. Items can be renamed, flipped or deleted, and saved with an optional note. Unsaved changes are protected when leaving the page. Other roles and archived cameras show the geometry read-only.

## Scene reference

In **Cameras → Camera settings**, choose the same reference recording used for lines
and zones. The recording must belong to this active camera, be fully uploaded and
have known dimensions and a thumbnail. Indexing is unnecessary. An administrator can
write up to 2,000 characters or select **Generate with AI**. Review the draft, remove
personal details and choose **Save reference**. Regeneration replaces the draft only
on success. **Clear** followed by **Confirm clear** removes the active text for future
jobs. Saving geometry and saving the scene are independent.

Generation uses the existing VLM deployment and [scene prompt](../configs/prompts/scene_reference.v3.md).
Drafts target 30–80 words of fixed landmarks and spatial relationships. Existing saved
text stays unchanged until edited or regenerated and saved.
For an approved external provider, set `SCENE_REFERENCE_EXTERNAL_PROVIDER_APPROVED=true`
in the backend deployment only after the provider is approved for these frames.
Up to three evenly spaced private previews are sampled locally within the configured
frame limit. Temporary files are removed before the HTTP call. Only images go to
the provider. Generation returns an editable draft and signed provenance.
An upload, a camera edit or a Process request never triggers draft generation.

| Under `/api/cameras/{id}/scene-reference` | Permission | Operation |
| --- | --- | --- |
| GET | `footage:read` | Current description or null, metadata and version (initially 0). |
| POST `/generate` | `cameras:manage` | Send `reference_video_id` to prepare a draft. |
| PUT | `cameras:manage` | Send `reference_video_id`, `base_version`, `description` and optional returned `draft`. |
| DELETE `?base_version=N` | `cameras:manage` | Clear the text at the expected version. |

Migration 0017 adds `camera_scene_references`, one row per camera. Saves record the
method, actor, timestamps and applicable AI prompt and configured model/version.
A clear keeps the version counter to reject stale writes (409). Audit entries omit
scene text. The camera setting holds no recording link or extracted image. Review the
description when moving a camera. [Job snapshots](Processing_Configuration.md#snapshot-and-recovery-boundary)
preserve the input used for earlier jobs.

### Scene verification

The full local gate passed with 1,820 Python tests passed, three skipped and 15
frontend tests passed. The [browser regression](../front/tests/browser/scene-reference.cjs)
used disposable API responses at desktop and phone widths. It covers unavailable
recordings, a timeout with manual edits, draft review, regeneration, keyboard focus,
saving, clearing and drawing a line and zone. All inference was mocked. Live draft
quality, caption quality and token use await a separate approved comparison.

To repeat the browser check, serve the front locally on port 3447 with
`npm --prefix front run dev -- --hostname 127.0.0.1 --port 3447`.
Use a disposable installation of `playwright-core`. Set `NODE_PATH` to its
`node_modules` directory and `CHROME_PATH` to the Chrome executable. Run
`node --test front/tests/browser/scene-reference.cjs` from the repository root.

## Verification

17 December 2026, on `feat/p07-camera-lines-zones` merged with `origin/main` at `85abfd6`:

- Full Python suite with a disposable migrated PostgreSQL database and an isolated Redis database: 298 passed, none skipped. This includes `tests/test_camera_configuration.py` (side convention, crossings, zone rules, snapshot capture) and `tests/test_camera_configuration_api.py` (versions, concurrency, foreign recording, archived camera, audit, permissions, snapshot immutability after a later edit).
- Migrations: downgrade from the earlier local 0005 and upgrade `0004 → 0005_indexing_jobs → 0006_camera_configurations` on the development database.
- Ruff and Black pass for the files this feature adds or changes, apart from pre-existing lines elsewhere in `routes/cameras.py`.
- Frontend: `tsc --noEmit` passes; `next build` succeeds with `NODE_ENV=production`.
- Browser check on an isolated backend/front pair with a synthetic 10-second test pattern: draw a line and a zone, rename, flip, drag a point, save version 1, reload, history, then **Process** captured version 1 with the flipped direction in the job snapshot. Test data and storage objects were deleted afterwards.

Not covered: real camera footage, P09 event production from this geometry, and multi-user editing in a browser (concurrency is covered by API tests).

On Windows Docker, Next.js may not notice a new route directory until `docker compose restart front` (or `FRONT_WATCH_POLLING=true`).
