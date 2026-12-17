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

## Verification

17 December 2026, on `feat/p07-camera-lines-zones` merged with `origin/main` at `85abfd6`:

- Full Python suite with a disposable migrated PostgreSQL database and an isolated Redis database: 298 passed, none skipped. This includes `tests/test_camera_configuration.py` (side convention, crossings, zone rules, snapshot capture) and `tests/test_camera_configuration_api.py` (versions, concurrency, foreign recording, archived camera, audit, permissions, snapshot immutability after a later edit).
- Migrations: downgrade from the earlier local 0005 and upgrade `0004 → 0005_indexing_jobs → 0006_camera_configurations` on the development database.
- Ruff and Black pass for the files this feature adds or changes, apart from pre-existing lines elsewhere in `routes/cameras.py`.
- Frontend: `tsc --noEmit` passes; `next build` succeeds with `NODE_ENV=production`.
- Browser check on an isolated backend/front pair with a synthetic 10-second test pattern: draw a line and a zone, rename, flip, drag a point, save version 1, reload, history, then **Process** captured version 1 with the flipped direction in the job snapshot. Test data and storage objects were deleted afterwards.

Not covered: real camera footage, P09 event production from this geometry, and multi-user editing in a browser (concurrency is covered by API tests).

On Windows Docker, Next.js may not notice a new route directory until `docker compose restart front` (or `FRONT_WATCH_POLLING=true`).
