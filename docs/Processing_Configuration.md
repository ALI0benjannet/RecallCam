# Effective processing configuration (P03)

Each explicit **Process** request captures the P01 `ProcessingConfig`, the exact
P07 camera configuration and processing-affecting deployment limits. A job keeps
those inputs across retries. Editing the camera or environment does not rewrite
queued, running or attempted jobs automatically. This supplements the source
specification's reproducibility requirements; P01 contracts and experiment
configuration requirements remain unchanged.

## Configure a profile

1. Copy [processing.example.json](../configs/processing.example.json) to
   `configs/processing.local.json`. The local file is excluded from Git and Docker
   image contexts. Compose mounts `configs/` at `/app/configs` for Python services.
2. Replace every `REPLACE_…` value with an agreed actual model/artifact version,
   selection policy and embedding space. Confirm both embedding dimensions with
   their encoder owners; the example dimensions are illustrative. Served VLM and
   LLM IDs must match `VLM_MODEL_ID` and the selected LLM model. When `LLM_MODEL_ID` is blank, one unambiguous model shared by all valid router routes can supply that identity; otherwise set `LLM_MODEL_ID` explicitly. Current prompts are
   `caption.v1` and `summary.v0.1`; never invent versions or use fixture models
   to make a production job appear ready.
3. Set `PROCESSING_CONFIG_PATH=/app/configs/processing.local.json` in the root
   `.env`. Recreate backend/worker after environment changes. Native development
   uses a path readable by its process. Leave it blank to register explicitly
   configuration-pending jobs. A configured unreadable or invalid profile returns
   HTTP 503; there is no fallback. JSON profiles are serialized P01 configuration
   inputs, not a replacement for experiment/Hydra tooling.
4. Configure the camera in administration, then explicitly request processing.
   **Processing queue → Processing settings** shows readiness and missing inputs.
   Existing incomplete, unstarted waiting jobs have **Resolve settings**, which
   rereads the deployment profile and captures missing camera configuration.
   Incomplete settings remain visibly pending after resolution.

The sample is intentionally incomplete. Supported model artifacts, prompts and
compatible vector spaces must be checked with actual stage implementations before
activation. Schema-valid settings do not prove service availability or accuracy.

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
