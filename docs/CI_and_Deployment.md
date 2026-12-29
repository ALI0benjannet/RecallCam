# P04 local validation pipeline

## Choose a scope during development

From the repository root, pick the smallest relevant check. Each run uses its own
disposable Compose project. Python scopes include the infrastructure their service
requires, including an isolated PostgreSQL test database and Redis.

| Command | Coverage |
| --- | --- |
| `python scripts/check.py front` | Build the frontend image only. Run npm tests, typecheck and the production build without starting backend, worker or databases. `frontend` is an alias. |
| `python scripts/check.py backend` | Build and start the API with dependencies, check lightweight runtimes, lint and format backend code and selected tests, migrate the test DB, check drift and run backend tests. |
| `python scripts/check.py worker` | Build the worker image, reuse it for migration, start the worker with dependencies, check cache permissions, offline CV and embedding runtimes and dependencies, lint and format worker code and selected tests, check migrations and run worker tests. |
| `python scripts/check.py backend worker` | Combine scopes in one project. Run shared setup and overlapping tests once. |
| `python scripts/check.py full` | Complete pre-merge gate. Calling the script with no scope does the same. |

Flags work too, e.g. `python scripts/check.py --frontend --backend`. Use `full` alone.
An unknown scope fails before Docker starts. Output defaults to step labels, test
counts and a bounded error tail. Add `--verbose` for full command output when diagnosing a failure.

Python scopes select whole `tests/**/test_*.py` modules by direct imports of
`recallcam_backend` or `recallcam_worker`, including imports inside functions.
Modules importing both run in either scope. Indirect-only imports, shared contracts,
scripts, migration changes and cross-stack integration need `full`. Even combining
all three service names runs only scoped checks. A scoped pass cannot authorize a merge.

## Run before completing a feature

The full gate first runs [agent context validation](Agent_Context.md) on the host.
Run `python scripts/context.py check` alone to diagnose routing errors without Docker.

From the repository root, with Docker and Compose v2 running, use the following command. The host needs Python 3.11 or newer, with no additional Python or npm packages installed locally.

```sh
python scripts/check.py full
```

On macOS use `python3 scripts/check.py` if that is your Python command. On Windows use `py -3 scripts/check.py` if Python is installed through the Windows launcher. The same script runs on both platforms. The first image build requires access to the dependency and container registries.

[The runner](../scripts/check.py) executes the full pipeline and returns zero only when its checks and stack cleanup succeed. It stops at the first failing step. Agents must fix failures and rerun before declaring a feature ready. If Docker or another prerequisite is unavailable, report the blocked check and leave verification pending.

| Step | What it verifies |
| --- | --- |
| Compose configuration and image builds | The current source builds into separate application, worker and frontend images. |
| Worker runtime | Locked CPU CV/embedding dependencies pass `pip check` and both declared-extra checks. With networking disabled, tiny random SigLIP and random YOLO11n weights exercise embeddings and the P08 adapter; CPU torchvision NMS and OpenCV encoding run. Non-root HF/CV caches are writable with and without volumes; analytics/sync is disabled. Backend/migrations contain no torch, transformers, Ultralytics or OpenCV runtime. |
| Stack startup | Migrations, bucket initialization and development services start together. |
| Python quality | Ruff and Black across backend, worker, shared code, tests and scripts. |
| Contracts | The generated schema bundle matches the current contracts. |
| Container integration | Current application migration, Redis, media and indexing heartbeats, fresh worker telemetry/core health probes, Qdrant, private storage write/read/delete, frontend API proxy and FFmpeg/FFprobe. |
| Database tests | A separate test database migrates to head without schema drift. All pytest tests run with the PostgreSQL and Redis integration variables set. |
| Frontend | TypeScript and production compilation with `NODE_ENV=production`. |
| Cleanup | Temporary containers, networks, volumes and runner image tags are removed. Docker build caches remain available for the next run. |

The [agent instructions](../AGENTS.md), [Claude entry point](../CLAUDE.md) and [branch workflow](Feature_Branches.md) require this command for feature work, including after integrating new main changes. Documentation-only edits still use link/content checks as described in AGENTS.md. Local validation is the current required check before merging. Hosted Actions execution is deferred and is not a merge prerequisite while this policy applies. Existing repository protection still applies.

## Isolation and limits

Each run uses a random `recallcam-check-` Compose project with separate images, volumes and a test database. It takes application settings from `.env.example` and uses disposable credentials. Personal application environment settings and `.env` values do not configure its services. The runner retains the caller's Docker context so it can use the installed engine.

The generated Compose configuration publishes no host ports and mounts no host source files. It tests the source snapshot built into the images. An already running development stack can keep using its own ports, files and data. Cleanup targets only the runner's project. On cleanup failure, the runner prints that project name and returns a failure. A forced process termination may require manual cleanup of that project.

These checks use synthetic records, mocked HTTP inference and offline random
SigLIP/YOLO architectures for packaging verification. They create no application
accounts, upload no footage, download no pretrained weights and send no requests to
VLM/LLM servers. Passing checks do not establish model quality, real indexing or
production readiness. Complete feature-specific acceptance checks as well and document
their scope.

## GitHub Actions deferred

The [workflow](../.github/workflows/ci.yml) is manual-only while the team uses local validation. Pushes and pull requests do not trigger hosted jobs. Its single job invokes the same `python scripts/check.py` command, so automatic triggers can be restored later without maintaining a second validation implementation.

[The first hosted run](https://github.com/ALI0benjannet/RecallCam/actions/runs/50117204582) could not start because GitHub reported an account billing lock. Resolving hosted execution is deferred by the team lead. No production deployment or hosting provider is selected by this pipeline.

## Check an existing development stack

For explicit service checks against your configured stack, run the following command.

```sh
docker compose exec -T backend python -m recallcam_shared.deployment_check
```

Add `--storage-roundtrip` to write, read and delete a unique tiny `deployment-checks/` object. This command returns a failure if cleanup of that object fails. The local validation runner always uses this flag against its disposable bucket. Use `--frontend-url` if the frontend has a different internal address, or `--timeout` to change the 120-second retry budget. Each operation has a finite timeout, so the last round can extend beyond the budget. Exception details and credentials are excluded from the check output.

## Verification record

On 17 December 2026 the earlier local container checks passed on macOS ARM64. Both images built, migrations through 0006 applied without schema drift, all 37 contracts matched and 301 Python tests passed. Ruff, Black, frontend typechecking, production compilation and all six service checks passed. The initial storage client context-manager error was corrected and its three tests rerun. Those checks preceded the single-command local runner.

The local runner's own verification is recorded in [Feature status](Feature_Status.md). Windows execution and native inference endpoint reachability require separate verification in their target environments.

The single-command runner subsequently passed on macOS ARM64 after integrating main at `bbc4710`. It ran 516 tests with PostgreSQL and Redis integration enabled, validated all 37 contracts, applied migration 0007 with no schema drift, passed Ruff and Black, completed the frontend production build, and passed service checks and disposable cleanup. Integration exposed a UI sample missing from the Python image and an LLM test inheriting a container URL. Packaging the public sample and explicitly setting the mocked test URL corrected both. The agent instructions and branch workflow require this local command. Hosted execution remains deferred.
