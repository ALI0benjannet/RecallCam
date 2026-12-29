# RecallCam agent instructions

Reuse reliable session context. Follow-ups alone need no reread, fetch or retest. Recheck affected facts for changed inputs, conflicts or requested verification. Work in-session unless delegation is requested. For long tasks retain goal, branch, decisions, checks and next step.

## Get only missing context

From root run `python scripts/context.py` with one row's arguments (or `python3`). Batch IDs or sections. Skip discovery when paths are known. No directory walks.

| Need | Arguments or direct path |
| --- | --- |
| Tracked work | `find summaries` finds IDs. `task P12 R11` for scope, status, handoffs and guides. Substitute actual IDs. |
| Assignment | `owner "Full Name"` |
| Guide | `docs playback` finds paths. `docs Standing_Queries` lists headings. `docs Standing_Queries#rule-modes spec#M4` reads sections. |
| Requirements | [Specification](docs/RecallCam_Cahier_des_Charges.md) prevails. Read relevant sections, surface conflicts, never edit it. |
| UI only | Follow [frontend](front/AGENTS.md), [Impeccable](.agents/skills/impeccable/SKILL.md) and [project rules](docs/Impeccable.md). |
| Git operations only | `git` or [branch procedure](docs/Feature_Branches.md) |
| CLI unavailable | Search [status](docs/Feature_Status.md) and [split](docs/Team_Work_Split.md) together by ID/keyword. [Direct routes](docs/Agent_Context.md#routing). |

## Team decisions

- Ask identity only for assignments. Clarify “Gheith”. Reuse explicit identity, never infer or commit it. Honor authorized requests and agreed priorities.
- For tracked work verify deliverable and direct dependencies against code, contracts, migrations and evidence. State planning snapshot and limits. Coordinate shared changes with owners and follow contract approvals.
- Before coding report each blocked step with upstream ID, full owner, missing output, impact, evidence and unblock condition. Separate unverified inputs. Continue independent work, label fixtures and recheck before integration.
- Update affected docs and status rows including downstream changes. Change split and regenerate PDF only for agreed ownership or dependency changes.

## Preserve system boundaries

- FastAPI owns requests, storage coordination and registration. Workers own indexing, scheduling, retention and alerts. Keep processing and playback conversion manual, each requiring an explicit administrator request.
- Queue one job per video in Redis using references only. Keep durable metadata and progress in PostgreSQL. Preserve private storage, source footage, camera time, permissions, retention, deletion, audit and evidence links.
- Index one video and one stage at a time. Preserve stage order, 5 FPS initial CV sampling, activity-based frame selection, tracking, timestamps, overlap deduplication and idempotent recovery. Caption supported facts only.
- Keep model inference external via configured HTTP adapters. Keep secrets private, document settings in `.env.example`, and version effective profiles and prompts. Keep query encoders internal and embedding spaces compatible. Respect dataset restrictions, provider privacy, citation checks and abstention. Never report simulated or unverified results as live evidence.
- For contract changes, regenerate affected schemas and fixtures and verify compatibility. Keep lock files and documented development commands current when dependencies change.

## Verification and output

- Inspect target and local changes first. Preserve teammates' work. Start features on fresh `feat/` from latest `origin/main`. Never commit features on main.
- Use smallest relevant check. Run `python scripts/check.py front`, `backend` or `worker` for services. Combine scopes. Docs only require content, link and diff checks.
- **Mandatory** `python scripts/check.py full` from root for shared/broad changes, before code completion and before merge. Reuse passing results on unchanged inputs. Fix failures before retrying. Rerun after code fixes or integrating main. Report blockers as pending. Never merge without passing.
- Redirect verbose logs to temporary files, preserve exit codes, wait for completion. Return one success line or first actionable error with nearby lines. Capture only affected views. [Validation help](docs/CI_and_Deployment.md).
- Push feature branch, integrate current main there, verify tested remote tip, respect reviews and branch protection.
