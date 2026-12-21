# RecallCam agent instructions

RecallCam is a video search and investigation platform with timestamped evidence. Work from the repository documents, not assumptions from a previous chat.

Follow the [feature branch workflow](docs/Feature_Branches.md). Work in the current session. Start each feature on its own `feat/` branch from the latest `origin/main`, push that branch, integrate the latest main and retest before merging. Never commit feature work directly on main.

## Team identity and task readiness

- Start with [Feature status](docs/Feature_Status.md) and [Team work split](docs/Team_Work_Split.md). Use the tracker for current progress and the work split for scope, ownership and handoffs. For planning questions, answer from the relevant rows and name the snapshot or verification limits. Avoid a repository-wide scan.
- At the start of a new chat, if the user's identity is unknown, ask which member is working: Mohamed Elgheith, Ali, Gheith Mahmoud, Boutheina or Ons. Clarify an ambiguous "Gheith"; Mohamed Elgheith and Gheith Mahmoud are different members. Reuse identity explicitly established in the current chat. Do not infer it from the operating-system account or Git author, or save personal session identity in committed files. Read-only orientation may proceed while awaiting the answer; wait to choose person-specific implementation work.
- Before implementing **each requested feature or subtask**, including a change of task mid-chat, look up its row and direct dependencies. Check only the relevant code, contracts, migrations and verification notes before relying on a handoff. Expand the search if evidence is missing, stale or contradictory. State the task ID, deliverable and readiness. Distinguish an unavailable output from one whose status is unverified.
- **If any requested step is blocked, tell the member explicitly before coding.** Lead with the blocked step. For every missing handoff, give the upstream task ID, assigned person's full name as listed in the work split, missing output, why it is needed and what will unblock the step. Cite the relevant repository evidence. Never substitute a task ID alone, blame someone for work absent from this checkout, or silently switch to fixtures.
- Keep the dependent step pending. Say which independent parts can start now or with labelled fixtures, and continue those within the requested scope. Recheck the real handoff before resuming integration. See the [example in the team guide](docs/Team_Work_Split.md#how-agents-select-work).
- Default to the member's assignments while honoring explicit requests for other authorized work. For Mohamed Elgheith, follow the [recorded priority](docs/Team_Work_Split.md#mohamed-elgheith-implementation-priority): P16 simulated RTSP ingestion is his last implementation feature. Coordinate shared contract/migration changes with their owners; follow the specification's contract approval rules. Never present a fixture, TODO, worker heartbeat or unvalidated index as completed live processing/retrieval.
- In the same change, update affected [feature status rows](docs/Feature_Status.md) whenever implementation, verification or handoff availability changes. Record partial work, remaining gaps and evidence, including checks skipped. Update the work split and regenerate its team PDF when agreed ownership or dependency expectations change. Keep the source specification unchanged.

## Read before implementation

1. [Cahier des charges](docs/RecallCam_Cahier_des_Charges.md): authoritative requirements, module specifications, scope, data contracts, evaluation, and acceptance criteria.
2. [Architecture](docs/Architecture.md): backend/worker boundaries, Redis queue, storage, HTTP inference, and deployment configuration.
3. [Sequential pipeline](docs/Sequential_Pipeline.md): indexing order, activity selection, redundancy handling, batching, and recovery.

For application/authentication work also read [PostgreSQL application design](docs/PostgreSQL_App_Design.md), [Authentication and administration](docs/Authentication_and_Admin.md) and [Recording library](docs/Recording_Library.md). For frontend work read [PRODUCT.md](PRODUCT.md), [DESIGN.md](DESIGN.md) and [frontend agent instructions](front/AGENTS.md); reuse the shared Tailwind/shadcn UI and notification patterns.

For R08-R13 agent/chat work, read [the agreed OpenAI Agents SDK and streaming direction](docs/Agent_Runtime_and_Streaming.md). R08 uses the Python `openai-agents` runtime; R12 includes checked streaming, tool cards and working indicators. Preserve the current conversation layout and [manual/inference-driven health](docs/Manual_Model_Health.md). Read [team testing](docs/Team_Testing.md) for the latest scoped acceptance and remaining work. Preserve R09 authorization, R11 evidence checks and provider privacy; coordinate R01 stream contracts and R13 history integration.

The architecture and pipeline supplement the cahier des charges; they do not override it. Revisit the relevant specification sections for each task. Surface conflicts rather than silently changing requirements or treating examples and recommendations as mandatory values. Record routine implementation decisions without unnecessarily blocking independent work.

## Architecture rules

- For frontend design, implementation and review, use the project-local [Impeccable skill](.agents/skills/impeccable/SKILL.md) with the [RecallCam integration rules](docs/Impeccable.md). Read existing product/design context first, retain the agreed UI system, and work in the current session without delegation unless explicitly requested. Load only references relevant to the task; do not apply this skill to backend-only work.

- FastAPI owns application logic, user requests/responses, uploads, storage coordination, video/job registration, job status, and the specified online query workflow.
- A separate background worker owns all video-indexing orchestration and processing. Share domain code and schemas in the same repository where useful.
- Keep all background and periodic work in the worker. FastAPI serves policy and preview requests; the worker runs [opt-in retention](docs/Recording_Retention.md) through the shared recording deletion path.
- Use a Redis-backed job queue. Queue one job per video using identifiers/storage references; manage chunks and batches inside that job. Keep video/image bytes and large outputs out of Redis.
- Recording upload/FFprobe/one-thumbnail generation belongs to the backend and never automatically enqueues processing. Administrators can explicitly request separate worker playback conversion after a decoding error; preserve originals. Read [Playback preparation](docs/Playback_Preparation.md) for RQ/JSON, durable outbox, recovery and deletion rules. Header media-worker presence means playback preparation, not indexing readiness.
- Keep durable metadata, tracks, events, and job progress in PostgreSQL. Preserve the specified vector, lexical/BM25, and object-storage representations. Qdrant is the specification's recommended vector database.
- VLM and LLM inference run in separate services reached through HTTP. Neither FastAPI nor the worker loads their weights or performs their inference in-process. Use provider adapters with normalized application interfaces.
- VLM/LLM serving is provider-neutral. Configure endpoints, API style, credentials, model IDs and model versions in private `.env`; commit its `.env.example` template. Resolve HTTP model references before capturing a job snapshot. Keep shared prompts, CV/encoder pins and pipeline policy in the tracked profile. Never hardcode model names or provider URLs in application code.

## Sequential indexing rules

Initial order for one video:

```text
Prepare video and timeline
→ CV, tracking, attributes, events, activity/redundancy selection
→ Visual embeddings
→ VLM chunk captions via HTTP
→ LLM summaries via HTTP
→ Text embeddings of captions and summaries
→ Validate/finalize indexes and record completion
```

- Start with one active indexing job and one model stage at a time. Finish the stage across the video before switching models; bounded batches, including size one, are allowed.
- Start CV sampling at 5 FPS, within the specification's range. Resolution and VLM frames per chunk remain configurable; candidate keyframe frequency is not a mandatory VLM request rate.
- Use activity and temporal change to select VLM inputs, then remove redundant views. Object presence alone is insufficient. Preserve tracking, dwell facts, static-period coverage, meaningful changes, and fallback checks for detector misses.
- Caption active chunks factually. Do not infer entry from a single still image, invent intent or timestamps, or repeat a previous event as a new event. Use original timeline metadata and supported tracking evidence.
- Preserve original footage, absolute/relative timestamps, and evidence links. Compression reduces repeated work, not elapsed source time. Maintain tracking continuity and avoid double-counting overlaps.
- Use the [P03 batch writer and recovery rules](docs/Worker_Orchestration.md#connecting-a-stage) for stage checkpoints and idempotent writes. Recover interrupted jobs and enqueue failures without duplicating events or vectors. Never label unfinished required work as complete.
- Reuse models throughout their stage. Coordinate resource release with services when needed; sequential requests do not automatically unload externally hosted models.

## Configuration and shared contracts

- Support different development platforms through configuration and adapters, not machine-specific application branches. There is no single Mac/Windows hardware target.
- Configure service URLs, model IDs, API styles, credentials, timeouts, storage, and supported devices. Commit a documented `.env.example`; exclude personal `.env` files and secrets.
- Use portable paths and stable storage keys. API and worker must reach the same stored data. Localhost addresses and GPU availability are deployment-specific.
- Use the [P01 processing contracts](docs/Processing_Contracts.md) for stage handoffs. Preserve identifiers, timestamps, evidence and producer versions. For contract changes follow the specification, regenerate the schema bundle, update the linked fixtures and run the contract checks.
- Version prompts and processing/model settings; capture effective settings per job without storing secrets. Keep compatible embedding spaces for indexing and retrieval.
- Preserve the specified privacy, dataset-licence, audit, citation, abstention, and deletion requirements. A configurable HTTP endpoint does not authorize sending restricted footage to an external provider.

For R14 standing queries, read [watch rules and notifications](docs/Standing_Queries.md).
Keep evaluation, scheduling and SMTP delivery in the worker; preserve rule ownership,
camera-local eligibility, publication fencing and durable unread/delivery state.

## Development and verification

- Inspect the relevant repository files before changing them. Read [README](README.md) and [Development](docs/Development.md). Check the tracker for current implementation and verification status.
- Compose runs frontend, backend, a media worker, migration service, PostgreSQL, Redis, Qdrant and SILO with persistent volumes. Only VLM/LLM inference stays native/external through HTTP. Read [Containers](docs/Containers.md) before deployment/configuration work. Playback conversion is explicitly enqueued; the worker also sweeps retention when enabled. Optional standby runs neither. Keep storage settings provider-neutral.
- Keep changes focused and reviewable. Do not overwrite unrelated teammate work. Preserve the source specification; document implementation choices separately.
- When scaffolding, document actual install, service-start, worker-start, lint, format, and test commands in a README and keep dependency/lock files consistent. Follow the specification's Python/tooling guidance.
- Use fixtures and mocked HTTP responses for integration work without model hardware. Keep real inference checks separate; never report fixture or repeated-image cache results as independent model benchmarks.
- For every code feature, run the full [local validation pipeline](docs/CI_and_Deployment.md) with `python scripts/check.py` from the repository root before declaring it complete or merging. Run it again after integrating new main changes. Fix failures and rerun. If it cannot run, explicitly record the blocker and leave verification pending. GitHub Actions is deferred while the team uses this local gate. Run feature-specific acceptance checks as needed and report results and limitations honestly. Prioritize contract, job recovery, timestamp/overlap, selection, provider-adapter, and evidence correctness checks as those components are implemented. Documentation-only changes need link/content checks rather than invented application test runs.
- Keep these instructions concise and update the linked documents when implemented behavior changes. Unresolved queue-library, storage-provider, and threshold choices are not already settled by illustrative examples.

Query encoder hosting is implemented by the internal [query embedding services](docs/Query_Embedding_Services.md). Reuse their pinned P10/P13 spaces and HTTP adapters; keep encoder weights out of the application API. Temporal grounding hosting remains separate.
