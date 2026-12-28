# RecallCam agent instructions

## Use context first

- Answer directly when reliable session context suffices. A follow-up alone never warrants reopening a file, fetching Git or repeating a check.
- Before reading, name the missing fact internally. Search by symbol, heading or task ID, then read the smallest relevant excerpt. Links below are options. Skip unrelated documents, directory scans and repeated reads.
- Reuse instructions, decisions and results while applicable. Recheck only the affected facts when scope or inputs change, evidence conflicts, or current verification is requested. Inspect the target and local changes before editing. Preserve teammates' work.
- Work in this session. Delegate only on explicit request. For long tasks retain a short handoff covering goal, branch, decisions, checks and next step.

## Look up only what the task needs

Example: for a spacing fix, use the frontend guide and component styles. Check the API only if behavior depends on it. Skip planning and Git documents unless needed.

| Need | Where to look if context is insufficient |
| --- | --- |
| UI design, implementation or review | [Frontend instructions](front/AGENTS.md) if not already loaded. Use [Impeccable](.agents/skills/impeccable/SKILL.md) with the [project rules](docs/Impeccable.md) for UI work only. |
| Current progress or verification | Relevant rows in [Feature status](docs/Feature_Status.md). State the snapshot or verification limit for planning answers. |
| Assignments, priorities or handoffs | Relevant rows in [Team work split](docs/Team_Work_Split.md) and direct dependencies only. |
| Requirements, acceptance or contract decisions | Relevant section of the [cahier des charges](docs/RecallCam_Cahier_des_Charges.md). It takes precedence. Surface conflicts and keep the specification unchanged. |
| Service boundaries, storage or deployment | Relevant section of [Architecture](docs/Architecture.md) or [Containers](docs/Containers.md). Use [Development](docs/Development.md) or [README](README.md) for missing setup commands. |
| Indexing or recovery | Affected stage in [Sequential pipeline](docs/Sequential_Pipeline.md), [P03 recovery](docs/Worker_Orchestration.md#connecting-a-stage) or [P01 contracts](docs/Processing_Contracts.md). |
| Application data, access or recordings | Pick the relevant [database](docs/PostgreSQL_App_Design.md), [access](docs/Authentication_and_Admin.md), [library](docs/Recording_Library.md), [playback](docs/Playback_Preparation.md) or [retention](docs/Recording_Retention.md) section. |
| Investigation and alerts | [R08–R13 runtime and streaming](docs/Agent_Runtime_and_Streaming.md), [R14 watch rules](docs/Standing_Queries.md) or [query encoders](docs/Query_Embedding_Services.md), as applicable. |
| Git operation or integration | Use the matching step in [Feature branches](docs/Feature_Branches.md) when branching, pushing, syncing or merging. Skip Git workflow lookups for ordinary questions and edits on a known branch. |

## Team decisions

- Ask identity only when it affects an assignment. Clarify ambiguous “Gheith”. Reuse established identity, never infer it from Git or the machine, and never commit it. Honor explicit authorized requests. Use agreed priorities when choosing work.
- For tracked implementation, establish ID, deliverable and readiness from known evidence or relevant rows. Verify direct dependencies. Coordinate shared changes with owners and follow contract approvals.
- Before coding a blocked step, identify each missing handoff by upstream ID, owner's full name, output, impact, evidence and unblock condition. Distinguish missing from unverified. Continue independent work, label fixtures and recheck before integration.
- Update affected documentation and status rows when behavior, verification or handoffs change. Update the work split and regenerate its PDF only for agreed ownership or dependency changes.

## Preserve system boundaries

- FastAPI owns requests, storage coordination and registration. Workers own indexing, scheduling, retention and alerts. Keep processing and playback conversion manual, each requiring an explicit administrator request.
- Queue one job per video in Redis using references only. Keep durable metadata and progress in PostgreSQL. Preserve private storage, source footage, camera time, permissions, retention, deletion, audit and evidence links.
- Index one video and one stage at a time. Preserve stage order, 5 FPS initial CV sampling, activity-based frame selection, tracking, timestamps, overlap deduplication and idempotent recovery. Caption supported facts only.
- Keep model inference external via configured HTTP adapters. Keep secrets private, document settings in `.env.example`, and version effective profiles and prompts. Keep query encoders internal and embedding spaces compatible. Respect dataset restrictions, provider privacy, citation checks and abstention. Never report simulated or unverified results as live evidence.
- For contract changes, regenerate affected schemas and fixtures and verify compatibility. Keep lock files and documented development commands current when dependencies change.

## Verification and output

- During edits, use the smallest relevant check. For service verification run `python scripts/check.py front`, `backend` or `worker`. Combine scopes in one run (e.g. `backend worker`). Use `full` for shared or broad changes. Reuse passing results for unchanged inputs. Fix the failing step before rerunning. Documentation-only edits need content, link and diff checks.
- **Full gate:** run `python scripts/check.py full` (default with no arguments) from the repository root before declaring a code feature complete and before merging. A successful run on the same tested revision satisfies both. Rerun after code fixes or integrating new main changes. If blocked, report the blocker and leave verification pending. Never merge without a passing gate.
- Redirect verbose logs to a temporary file and preserve the exit code. Return one line on success. On failure, show the first actionable error and a few nearby lines. Expand only as needed. Wait for completion signals instead of frequent polling. Capture only the affected view when visual evidence is needed. See [validation](docs/CI_and_Deployment.md) for prerequisites or troubleshooting.
- Start features on their own `feat/` branch from latest `origin/main`. Never commit feature work on main. Push the feature branch, integrate current main there, verify the tested remote tip and respect review and branch protection rules.
