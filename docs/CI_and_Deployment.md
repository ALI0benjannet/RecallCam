# P04 CI and deployment verification

## Existing work

The project already had a full development Compose deployment, shared Python and frontend images, locked dependencies, portable service and model URLs, bucket initialization, migrations and persistent volumes. P03 supplies separate indexing consumer presence. These parts are retained.

## Continuous integration

[RecallCam CI](../.github/workflows/ci.yml) runs on pushes to `main` and `feat/**`, pull requests and manual dispatch. It needs no repository secrets or model server. Workflow permissions are read-only. A newer run for the same ref cancels the old one.

| Job | Checks |
| --- | --- |
| Python and database integration | Install the locked dependencies, Ruff, Black, generated contract schema, fresh migration, schema drift and pytest using disposable PostgreSQL and Redis. |
| Frontend build | Locked npm installation, TypeScript and production compilation with Node 22. |
| Container integration | Build both application images, start the full isolated stack, verify services and storage, remove its volumes on completion. |

The database tests use a dedicated database through `RECALLCAM_TEST_DATABASE_URL` and a dedicated Redis instance through `RECALLCAM_TEST_REDIS_URL`. Keep those separate from application and manual-test databases. They contain synthetic records and mocked model responses.

The workflow follows GitHub's [PostgreSQL service container](https://docs.github.com/en/actions/tutorials/use-containerized-services/create-postgresql-service-containers) and [concurrency](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency) guidance. Compose uses [startup waiting](https://docs.docker.com/reference/cli/docker/compose/up/) and a separate application check because a running process alone does not establish service availability.

This is validation of the development deployment. Publishing images, production hosting, TLS, backups and automatic production deployment are outside this change. Branch protection and required status checks are repository settings and are not changed by adding a workflow.

## Deployment check command

With the configured application running, execute from the repository root.

```sh
docker compose exec -T backend python -m recallcam_shared.deployment_check
```

This verifies the current database migration, Redis access, media and indexing heartbeats, Qdrant readiness, bucket access, the frontend login page, proxied backend liveness, unauthenticated API denial, and the installed FFmpeg/FFprobe executables. It retries unsuccessful checks for up to 120 seconds and returns nonzero on failure. Output contains check names and avoids provider exception details and credentials.

For an explicit storage write/read/delete check, use the following command.

```sh
docker compose exec -T backend python -m recallcam_shared.deployment_check --storage-roundtrip
```

The optional check creates a unique tiny `deployment-checks/` object and attempts to delete that exact key even after a read failure. A failed cleanup fails the check. It never uploads footage or creates users, jobs or index records. Successful worker presence is compatible with indexing paused for missing stages. It does not prove that inference, indexing or playback conversion succeeds.

Use `--frontend-url` for a deployment whose frontend address differs from `http://front:3000` as seen by the backend container. `--timeout` sets the retry budget. Each individual operation has a finite timeout, so the final round may extend beyond that budget.

CI uses `.env.example` plus disposable test values and a unique Compose project. Local checks against an existing deployment use its configured `.env`. Never print resolved Compose configuration when it contains private credentials. `docker compose config --quiet` validates without printing values. CI removes only its own disposable project volumes.

## Verification record

Verification results are recorded in [Feature status](Feature_Status.md). A workflow file being present does not establish a successful hosted run. Native model endpoint reachability and Windows execution need separate verification in their target environments.

On 17 December 2026, isolated local Compose checks passed on macOS ARM64. Both images built, migrations through 0006 applied with no schema drift, all 37 contracts matched, 301 Python tests passed, and Ruff and Black passed. Frontend TypeScript and production compilation passed with `NODE_ENV=production`. The service checker passed all six checks including the storage round trip. An initial probe client context-manager error was corrected and its three tests rerun.

[Hosted run 50117204582](https://github.com/ALI0benjannet/RecallCam/actions/runs/50117204582) could not start any job. GitHub reported that the account was locked due to a billing issue. Hosted execution and merge remain pending. The workflow also passed actionlint 1.7.7 locally.
