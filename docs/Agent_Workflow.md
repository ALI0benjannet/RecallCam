# RecallCam agent workflow

Use these roles for repository development. They are separate from the VLM and LLM services that RecallCam calls at runtime.

| Development tool | Orchestrator | Coding agent |
| --- | --- | --- |
| Codex | GPT Astra 6.3 (`gpt-6.3-astra`) | GPT Sol 6.1 (`gpt-6.1-sol`) |
| Claude Code | Claude Opus 5.5 | Claude Sonnet 5.5 |

1. The orchestrator follows [AGENTS.md](../AGENTS.md), identifies the member and task, checks [feature status](Feature_Status.md) and reports missing handoffs before implementation. It owns architecture, scope, interface decisions and review.
2. When code is needed, the orchestrator delegates code and test writing to the named coding agent. Give it the task ID, agreed inputs and outputs, allowed files, constraints and checks. Assign disjoint files for parallel work. A delegated coding agent implements its assignment directly without starting another agent.
3. The orchestrator reviews the combined changes against the specification, runs relevant checks, routes fixes back to the coding agent, then updates documentation and the tracker. Report what was verified and any unresolved dependencies. Planning, review and documentation alone do not require a coding agent.

These are team preferences. The host determines available models and delegation capabilities. If a requested role is unavailable, disclose the limitation and the actual fallback. Never claim a model ran based on this file alone.
