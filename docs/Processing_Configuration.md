# Effective processing configuration (P03)

Each explicit **Process** request captures the P01 `ProcessingConfig`, the exact
P07 camera configuration and processing-affecting deployment limits. A job keeps
those inputs across retries. Editing the camera or environment does not rewrite
queued, running or attempted jobs automatically. This supplements the source
specification's reproducibility requirements; P01 contracts and experiment
configuration requirements remain unchanged.

## Shared team baseline

[`configs/processing.baseline.json`](../configs/processing.baseline.json) is the
tracked, secret-free team default. Compose and `.env.example` point to
`/app/configs/processing.baseline.json`; the existing configuration mount makes it
available to backend and worker. Team members use the same model identities,
versions, embedding spaces, prompts, sampling and batch policy. Neither this profile
nor alternate secret-free profiles are excluded by Git or Docker ignore rules.

For an agreed experiment or deployment-specific profile:

1. Copy [processing.example.json](../configs/processing.example.json) to a
   descriptive tracked filename, or to an ignored local filename such as
   `configs/processing.local.json`. The local file is excluded from Git and Docker
   image contexts.
2. Replace every `REPLACE_…` value with an agreed actual model/artifact version,
   selection policy and embedding space. Confirm both embedding dimensions with
   their encoder owners; the example dimensions are illustrative. Served VLM and
   LLM IDs must match `VLM_MODEL_ID` and the selected LLM model. When `LLM_MODEL_ID` is blank, one unambiguous model shared by all valid router routes can supply that identity; otherwise set `LLM_MODEL_ID` explicitly. Current prompts are
   `caption.v2` and `summary.v0.1`; never invent versions or use fixture models
   to make a production job appear ready.
3. Set `PROCESSING_CONFIG_PATH` in the root `.env` to the profile's container path
   (or a path readable by a native process). Compose uses the shared baseline when
   the variable is absent. Recreate backend/worker after environment changes. Leave
   the path explicitly blank to register configuration-pending jobs. A configured
   unreadable or invalid profile returns HTTP 503; there is no fallback. JSON
   profiles are serialized P01 configuration inputs, not a replacement for
   experiment/Hydra tooling.
4. Configure the camera in administration, then explicitly request processing.
   **Processing queue → Processing settings** shows readiness and missing inputs.
   Existing incomplete, unstarted waiting jobs have **Resolve settings**, which
   rereads the deployment profile and captures missing camera configuration.
   Incomplete settings remain visibly pending after resolution.

| Setting | Team baseline |
| --- | --- |
| CV | YOLO11n, exact SHA-256-pinned `yolo11n.pt` from the P08 evaluation. |
| Tracker | RecallCam's existing ByteTrack implementation, identified by its source SHA-256. |
| Visual embeddings | `google/siglip-base-patch16-256-multilingual`, pinned revision, 768 dimensions. |
| Text embeddings | `intfloat/multilingual-e5-base`, pinned revision, 768 dimensions. |
| Captions | `gemini-3.5-flash-lite`, provider-managed Gemini alias, `caption.v2`. |
| Summaries | Existing team `gemini-3.5-flash-lite` route, explicitly provider-managed version, `summary.v0.1`. |
| Sampling/chunking | 5 CV FPS; 10-second chunks, 2-second overlap, candidate keyframe every 2 seconds. |
| Selection/batching | Existing activity and redundancy policies, source-versioned; batch size one. |

These are the existing implemented baseline encoders and the evaluated small
YOLO detector, not a new model comparison result. Both embedding dimensions are
768; the older custom-profile template incorrectly illustrated E5 as 384 and has
been corrected. Embedding-space IDs include the pinned model revision and the
current pooling/prefix policy to avoid mixing incompatible vectors.

The current baseline VLM is a hosted Gemini model, so its revision is explicitly
provider-managed: the model alias is not an immutable weights pin. Earlier local
Qwen runs used the Qwen3-VL-4B-Instruct upstream target (`ebb281ec…`) and the
earlier [local smoke check](Live_VLM_Verification.md) did not capture an immutable
serving-artifact checksum. Installations using a local VLM must serve the agreed
model and record their actual conversion/quantization for experiments; this
profile does not claim identical numerical results from different conversions.

## Deployment settings and use

1. Keep credentials, service URLs, device choices, model-cache/weights directories
   and the profile's filesystem path in private `.env`. These vary by deployment.
   Model choices and algorithm policy live in the committed profile. The configured
   served IDs must agree with `VLM_MODEL_ID` and `LLM_MODEL_ID`; `.env.example` now
   supplies the shared Gemini ID, while endpoints and credentials remain private.
2. Use `PROCESSING_CONFIG_PATH=/app/configs/processing.baseline.json` in Compose.
   Native development can use `configs/processing.baseline.json`. Compose uses the
   shared default when the variable is absent; an explicitly blank value still
   creates configuration-pending jobs. Python `Settings` retains its explicit-path
   behavior for isolated callers/tests. Recreate backend/worker after `.env` changes.
3. Save camera lines/zones and explicitly choose Process. Existing incomplete,
   unstarted waiting jobs can use **Resolve settings**. Already attempted jobs keep
   their captured profile; use a new revision to change their inputs. A complete
   profile does not bypass missing camera configuration or the stage/publication gates.
4. For an agreed experiment, copy [processing.example.json](../configs/processing.example.json)
   to a descriptive tracked filename, complete its placeholders, increment its
   revision and select it explicitly. Never put credentials or machine-specific
   paths in a profile. Update source hashes if the tracked tracker/selection policy
   changes; changing an encoder, its preprocessing or pooling also needs a new
   embedding-space ID and matching query encoder configuration.

A configured unreadable/invalid profile returns HTTP 503; there is no silent fallback.
JSON profiles serialize P01 inputs and do not replace experiment/Hydra tooling.
No frozen P01 schema, queue contract or database migration changes in this feature.

## Model files and downloads

Committing configuration does **not** download model weights. For this change only
public metadata/config JSON was fetched, and the recorded P08/P10/P13 pins were
cross-checked. The shared baseline VLM is hosted Gemini and needs no local VLM
weights; the earlier Qwen installation remains available in LM Studio as an
alternative. Availability of YOLO/SigLIP/E5 in the user's cache is unverified; no
Docker, cache, serving or inference probe was run, and no model weights were downloaded.

CV requires its matching file in `CV_WEIGHTS_DIR` before the perception stage, as
[documented in P08](Perception.md#configured-stage). Its immutable public source is
[YOLO11n at the pinned repository revision](https://huggingface.co/Ultralytics/YOLO11/blob/8b8ac7d1fae7468f85dbf89670dd66f41f485aab/yolo11n.pt).
SigLIP/E5 use the persistent Hugging Face cache. Their existing adapters may download
missing artifacts at the first **actual indexing attempt**. This work did not start
an attempt or change that behavior. Slow/missing downloads remain an operational
setup concern, not a completed readiness check. Users can provision caches later.

Upstream references: [SigLIP pinned config](https://huggingface.co/google/siglip-base-patch16-256-multilingual/blob/8952a4eafcde3cb7ab46b1dd629b33f8784ca9c6/config.json),
[E5 pinned config](https://huggingface.co/intfloat/multilingual-e5-base/blob/d128750597153bb5987e10b1c3493a34e5a4502a/config.json),
[Gemini OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai),
[Qwen upstream revision](https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct/tree/ebb281ec70b05090aa6165b016eac8ec08e71b17).

## Snapshot and recovery boundary

[The internal envelope](../shared/src/recallcam_shared/processing_profiles.py)
`processing-snapshot/1` stores:

- P01 configuration: six models, prompt versions, selection policy, sampling,
  chunking and batching. `profile_revision` preserves its human revision.
- Exact P07 geometry, reference frame and camera revision.
- VLM/LLM API style, timeout/retry/output limits, VLM frame/image limits,
  CV/embedding devices and single-job concurrency policy.
- Selected HTTP model IDs and machine-readable incomplete-input reasons.

The effective revision is SHA-256 of the normalized typed envelope excluding its
self-referencing P01 `config_revision`. The P01 field and job revision both use
this digest. Worker admission checks the envelope, hash, camera and source before
creating an attempt. Older snapshots require explicit resolution. No profile path,
endpoint URL, API key or storage credential is copied into the envelope/public view.
Endpoints and credentials remain deployment settings and may rotate; operators
must preserve model identity and the applicable footage privacy policy.

`POST /api/jobs/{job_id}/configuration` requires `jobs:manage`. It locks the video
then job, validates the original, and updates the job and staged index revision in
one transaction. It preserves job ID, index revision, FIFO order, outbox and
captured camera geometry. Only a missing camera snapshot captures the latest P07
revision. Attempted jobs, saved stage work, non-waiting jobs and validated/published
revisions cannot change. Already complete snapshots return unchanged. The action
is audited against the video. **Retry** keeps original attempted settings; changing
attempted inputs requires a new job/revision under the existing active-job policy.

## Stage integration

Use `writer.settings` for P01 models/sampling/chunking and `writer.camera` for
geometry. Use `writer.execution_settings(deployment_settings)` for captured
processing limits, devices and model IDs combined with current HTTP addresses and
credentials. Never reread a mutable profile inside a stage. Every factory in the production runtime uses this binding.
Online query limits and query-time R10 inspection stay request/deployment policies.

**Production wiring is implemented.** The [full runtime](Full_Processing_Pipeline.md) registers all seven factories and binds P15 publication to each claim. Real profile/artifact provisioning and user-run acceptance remain pending. This change runs no real indexing job and publishes no searchable recording.

## Verification

Synthetic checks cover profile validation, secret exclusion, deterministic hashes,
tamper detection, HTTP policy binding, missing configuration, saved geometry/FIFO,
atomic revision metadata, attempted-job rejection and retry immutability. PostgreSQL
tests use the disposable local gate. On 20 December 2026, the full
`python scripts/check.py` pipeline passed on macOS ARM64: **1,079 passed, one skipped**;
Ruff, Black, all 37 frozen schemas, migrations through 0012, schema drift, storage/service
checks, frontend typecheck/production build and disposable cleanup passed. Documentation
link targets and personal/example environment key parity also passed. No live model,
real indexing/publication, browser visual review or footage throughput check was run.

## Shared baseline verification limits

The shared baseline from `feat/p04-shared-processing-config` is merged with the full
worker assembly on `feat/p03-full-processing-pipeline`; Compose and `.env.example`
select it by default. The user performs the full local validation gate and live
recording acceptance. No full-gate or live-acceptance result is claimed here, and no
model weights are committed to Git. A configured profile is a readiness snapshot, not
proof that weights, services or an index are healthy.
