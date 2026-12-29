# R14 standing queries and notifications

Owner: Mohamed Elgheith. This application/worker integration reuses the existing
P09 events, P15 publication catalogue and R02–R05 query components. It changes no
frozen P01/R01 contracts. Standing queries are a Stage 2 feature; deployment activation
remains opt-in after MVP validation. P16 simulated RTSP remains Mohamed Elgheith's last
implementation feature.

## Behavior

Supervisors and administrators manage their own rules. Each rule has a camera, purpose,
recording-time schedule, enabled state and delivery preference. Operators cannot create
rules or read these notifications. Rules never notify another account or an arbitrary
email address. The owner receives both the stored in-app notification and, when requested,
email at their current account address.

An upload alone triggers nothing. The worker discovers **new successfully published
revisions**, filters camera/owner/state and recording time, and evaluates matching rules.
The durable catalogue acts as the publication inbox; a missed Redis wakeup loses no work.
There is no periodic LLM polling. All scheduling, evaluation, retries and SMTP sending
run in the worker, separately from the sequential video indexing consumer. FastAPI only
serves configuration, notification and interactive query requests.

### Rule modes

- **Structured event:** choose ENTRY, EXIT, ZONE_ENTER, ZONE_EXIT, STOP, DWELL or
  LOITERING, optional object filter and camera line/zone. Duration conditions apply only
  to duration events, using their time inside the selected schedule. Query the persisted
  event/track records, preserve source IDs and evidence, and apply the support threshold.
  No LLM or encoder request is necessary. Event mode does not accept extra free-text
  conditions that would otherwise be silently ignored.
- **Description:** use R02 to compile the description once when saving. The sensitive
  filter still applies. Camera and schedule fields constrain evaluation; date expressions,
  counts, summaries and cross-camera plans are rejected as watch descriptions. The worker
  reuses HTTP/index retrieval on only the new revision and eligible period, then uses the
  configured HTTP LLM with `configs/prompts/standing_query.v1.md` to check candidate captions.
  Only captions fully inside the eligible candidate/schedule window, supplied candidate
  IDs and exact supporting caption quotes are accepted; boundary-spanning captions
  cannot prove that an action happened inside the schedule. A caption
  omission can cause a miss; semantic matching is not a guarantee of exhaustive detection.
  At most eight candidates per schedule window are verified. No frames are sent to the
  text LLM, and no weights are loaded by this evaluator.

The support cutoff defaults to 0.65 per rule. CV confidence and model support estimates
are uncalibrated; do not present these as measured probabilities. More than 500 event
candidates in one window produces a visible failure requiring a narrower rule. Missing
services/captions produce a retryable evaluation failure, not an asserted zero match.

### Recording-time policy

Schedules use the camera timezone captured when the rule is saved, not upload time or
host time. Dates are inclusive camera-local dates; daily end is exclusive. Overnight
schedules and their weekday/date restrictions belong to the starting day. Both daily
times blank means all day. Intersections constrain search and duration calculations.

By default, footage captured before rule creation is excluded. **Include older footage
indexed after this rule was created** permits later archive uploads, while still ignoring
already published recordings. Paused rules accumulate no new evaluations; resuming catches
up on eligible publications since rule creation. Full edits increment the rule version;
pausing/resuming does not, and completed evaluations do not repeat on a toggle.

## Persistence and recovery

Migration `0015_standing_queries` adds:

| Table | Contents |
| --- | --- |
| `watch_rules` | Owner, camera, version, timezone, configuration and compiled plan |
| `watch_evaluations` | One record per rule/version/published revision; status, attempts, due time and failure |
| `notifications` | Owner, rule/version, recording/revision, deduplication key, evidence, read state and SMTP outbox state |

A PostgreSQL session advisory lock serializes this worker maintenance loop across worker
replicas. Evaluation claims are durable; interrupted running work becomes eligible after
ten minutes. Errors back off and retry up to five attempts; the owner can explicitly retry
failed checks from the page. Account/role, enabled state, rule version and publication are
rechecked before results commit. No obsolete in-flight result creates a notification.

Notification uniqueness includes rule/version and a source-based match key. Replay updates
existing evidence without resetting read/email state. Reprocessing can be evaluated as a
new revision; identical source matches retain their notification identity when their match
key is unchanged. Changed tracks/segmentation can change identity; this is not person
re-identification. Editing the condition deliberately creates a new rule version.

Recording deletion cascades derived notification/evaluation records. Deleting a rule removes
its notifications and evaluation history, while preserving recordings. Deleting an account
cascades its rules/notifications. Notification reads hide deleting/unpublished/stale evidence;
role revocation also stops future evaluation/delivery.

## In-app delivery

The header bell shows an unread count only when greater than zero. Its menu shows the
latest five notifications, prioritizing unread items; recent read items remain when the
unread count is zero. `/notifications` provides paginated history, mark-read/all-read,
email retry and private evidence playback at the original recording offset. Opening the
menu alone does not mark everything read. Reviewing an item or selecting Mark all read
does. Playback URLs remain temporary and are never stored in notifications.

`/api/notifications/live` is an authenticated WebSocket. The JWT is sent in its first frame,
never its URL, and expiry/account/role are rechecked while connected. Worker Redis pub/sub
carries only a user-scoped invalidation signal; the authenticated GET remains authoritative.
The client reconciles every 15 seconds while visible and on focus so reconnect/Redis loss
cannot permanently hide saved notifications. This polling calls no model.

## Email and environment

All settings are in `.env.example`, with matching keys added to private `.env` without
replacing existing credentials. No dependencies or model identities are added.

| Variable | Example / meaning |
| --- | --- |
| `STANDING_QUERIES_ENABLED` | `false`; explicit Stage 2 activation |
| `STANDING_QUERY_INTERVAL_SECONDS` | `10`; worker discovery cadence |
| `STANDING_QUERY_PROMPT_PATH` | `/app/configs/prompts/standing_query.v1.md` |
| `APP_PUBLIC_URL` | `http://localhost:3000`; browser-reachable link for recipients |
| `SMTP_ENABLED` | `false`; email delivery opt-in |
| `SMTP_HOST` | `smtp.gmail.com` |
| `SMTP_PORT` / `SMTP_SECURITY` | `587` / `starttls`; SSL is also supported with an appropriate port |
| `SMTP_USERNAME` | Sender account; fill privately |
| `SMTP_PASSWORD` | SMTP app password; fill privately, never commit |
| `SMTP_FROM_EMAIL` | Sender email; fill privately |
| `SMTP_TIMEOUT_SECONDS` | `15` |

SMTP uses verified TLS and authentication. Email contains a generic notice and an
application link, with no footage, captions, question text, signed links or attachments.
The recipient is resolved from the current account at delivery. Failed sends retry with
backoff up to eight attempts, with status/error visible and an explicit retry action.
An SMTP server can accept a message immediately before a worker crash: delivery is
**at least once**, with a stable Message-ID, not a claim of exactly-once email. In-app
notification creation is idempotent.

Apply migration and recreate containers when ready; filling `.env` alone does not update
running containers:

```sh
docker compose build backend worker front
docker compose run --rm migrate
docker compose up -d backend worker front
```

Enable standing queries only after the agreed MVP gate, then enable SMTP after filling
credentials. Enabling SMTP is an authorization to send requested notification emails.
No email is sent during automated checks.

## Verification

See [29 December deployment measurements and Gemini spot checks](Live_VLM_Verification.md) for the recorded scope and limits.

Implemented on `feat/r14-standing-queries`, based on main `1b9fd0a`. The complete
local gate passed: **1,375 Python tests passed, 3 skipped**, **10 frontend tests**,
Ruff/Black, all 37 processing contracts, migration 0015/schema drift, container
integration, TypeScript/production build and disposable-stack cleanup. API/worker
tests cover rule CRUD/version conflicts, role checks, camera/time eligibility,
duration clipping, replay/restart recovery, revocation, deletion, description
verification, caption-boundary exclusion, WebSocket authentication and SMTP retries.
These use synthetic published metadata, events and mocked model/SMTP calls.
The legacy publication-migration test was updated to remove/restore the new
foreign-key dependants when recreating its historical schema. No graphical/browser testing,
real provider request, real email, application-data mutation or live-stack restart is part
of this verification. Rendered UI, real description-model quality and Gmail delivery remain
unverified. Simulated-stream latency and the 30-second Stage 2 acceptance target require P16.
