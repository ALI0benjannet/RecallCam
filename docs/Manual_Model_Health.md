# P04 manual model health and request observations

Decision: Mohamed Elgheith, 21 December 2026. This supersedes periodic model discovery
and automatic startup/idle warm-up in the normal worker path. Resource/infrastructure
telemetry stays automatic; **model inference is never triggered by a timer or page load**.

## Two observation events

1. The user explicitly checks LLM, VLM or both in the header or System Health page.
2. A real application inference request succeeds or fails: LLM planning/summaries,
   answering-agent turns, VLM captions and clip inspection.

GET `/api/services/status` and `/api/services/metrics` read cached outcomes only. Their
existing visible-tab polling may continue, consuming **zero provider requests**. The
worker's periodic resource/core-service collector also only reads model observations.
The normal collector no longer instantiates the old `ModelReadiness` helper.

A recorded green/red result remains the last observed result until another explicit
check or real request changes it. It is not a promise of continuous availability.
UI rows show the observation time and whether it came from a manual check or request.
An unobserved configuration is neutral/Not checked, not a fabricated outage. Age alone,
a missing worker heartbeat or a failed dashboard GET does not mark a model down.

## Explicit refresh

`POST /api/services/models/{llm|vlm}/check` requires authentication and `queries:create`.
The backend performs this bounded user-request operation synchronously; there is no
background job, scheduler, startup probe or periodic generation. Clients cannot supply
a provider URL, arbitrary prompt or API credential through this route.

- Prompt: `Reply OK.` Only a user message, no chat history, tools, retrieval context,
  footage or image. Maximum output allowance: **8 tokens**.
- The LLM uses the configured router/project cooldown policy, not LM Studio `/models`.
  Transient retries are disabled for the check. Configured bounded failover can still
  try another eligible route after a failed route; do not describe that as exactly one
  physical provider request when failover occurs. Duplicate keys share project cooldowns.
- VLM uses its configured native LM Studio chat or OpenAI-compatible endpoint, once,
  with no retries. A text-only test verifies response availability, not vision accuracy
  or the image encoder's warm-up. Native requests disable storage and integrations.
- A well-formed accepted model response is enough. A tiny generation cap may truncate
  text or spend its allowance on reasoning; the check does not require the literal OK
  string or claim answer quality. A failed/invalid provider response is recorded as down.
- `MODEL_HEALTH_PROBE_TIMEOUT_SECONDS` defaults to 30 (range 1–120). The UI bounds its
  wait and disables repeat clicks while checking. A Redis ownership-token lock coalesces
  simultaneous checks for the same configuration, with a process-local fallback.

Header **Refresh models** and dashboard **Check models** explicitly check both. Each row
also has an individual check button to avoid testing the other service. Dashboard
**Refresh metrics** only fetches application metrics and cached model outcomes. All
results use existing top-right notifications; opening a disclosure makes no model call.

## Actual inference updates

Shared HTTP LLM/VLM adapters record the final outcome of real requests. The SDK model
also observes streamed/non-streamed answering turns, so actual agent use can recover a
red state or record a failure without a separate probe. Routing retries are one logical
outcome: successful failover leaves the logical LLM service healthy. User cancellation
and invalid local VLM inputs do not claim provider failure. Business-answer accuracy and
unsupported evidence remain R11/R16/R17 concerns, not model availability measurements.

Observations are not emitted by explicit mocked transports or injected scripted SDK
models. No fixture response should become evidence of a live provider's availability.
Observation storage failures are best effort and do not change inference results.

## Storage and configuration identity

[`model_observations.py`](../shared/src/recallcam_shared/model_observations.py) stores a
small, non-expiring last observation in Redis under
`recallcam:models:observed:<role>:<configuration-hash>`, plus process-local fallback.
It holds role, success/failure, UTC time, source and a sanitized error code. No prompt,
response, image, credential, endpoint or project name is stored there. Persistent Redis
volumes retain it across ordinary app/container restarts; clearing Redis can remove it.

The opaque identity includes endpoint/protocol/model/credential and router configuration.
Changing them therefore starts with an unknown state instead of reusing the old server's
green result. Atomic writes keep a delayed older observation from replacing a newer one.
The header can retain a known same-configuration observation if passive cache reads are
temporarily unavailable. Frontend credentials remain excluded.

The legacy `loaded` field is retained for compatibility: a successful VLM request proves
it responded at the recorded time. It is **not** current residency/VRAM telemetry. The
last-response wording and timestamp are authoritative. No load/unload/admin API is used.
The old `HEALTH_MODEL_PROBES_ENABLED` / `VLM_STARTUP_WARMUP_ENABLED` flags remain accepted
for configuration compatibility but are not invoked by normal telemetry; examples and
the local environment set them false. Related legacy retry settings no longer schedule
warm-up. Recreate backend and worker after applying configuration/source changes.

## Implementation and manual review

Feature branch: `feat/manual-model-health`, based on main `6ffb6c3`. Implemented but
**unverified**, following the user's instruction to test personally. No model requests,
browser checks, test suite, full local gate or app rebuild/start were run for this change.
Only source formatting was performed. Fixture regression definitions were added/updated
for tiny stateless probes, observation recovery/configuration identity, mocked-adapter
isolation, no automatic model traffic and worker-staleness independence; they were not run. Keep it separate from the UI refinement until
the user reviews both. Existing router cooldown/per-call deadline findings remain open
with Ons; this feature does not claim to fix or validate those separately.

Manual checks: opening/refreshing a page generates no provider traffic; an explicit
individual check sends only the tiny prompt; status persists without re-probing; a real
failed call turns it red; a later successful call recovers green; Stop does not mark a
provider down; changing model/credential config starts neutral; backend/worker outages
do not erase recorded model outcomes; and operators cannot change probe URLs/prompts.
Confirm LLM routing, both VLM API styles, Redis restart/fallback/concurrent checks and
provider-rejection cases before declaring the feature verified. The usual local gate
remains to be run before claiming automated verification.
