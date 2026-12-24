"""Run RecallCam's local validation pipeline using Docker Compose and disposable data.

From the repository root run python scripts/check.py. No host packages or models required.
"""

import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def environment() -> dict[str, str]:
    """Use checked-in example values, overriding personal application environment values."""
    env = os.environ.copy()
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip()
    env.update(
        COMPOSE_PROJECT_NAME="recallcam-check-" + secrets.token_hex(6),
        JWT_SIGNING_KEY=secrets.token_hex(32),
        POSTGRES_USER="recallcam_check",
        POSTGRES_DB="recallcam_check",
        POSTGRES_PASSWORD="disposable-local-check",
        DATABASE_URL="postgresql+psycopg://recallcam_check:disposable-local-check@postgres:5432/recallcam_check",
        RETENTION_SWEEP_INTERVAL_SECONDS="60",
        HEALTH_MODEL_PROBES_ENABLED="false",
        STANDING_QUERIES_ENABLED="false",
        SMTP_ENABLED="false",
        VLM_STARTUP_WARMUP_ENABLED="false",
        # Deployment model choices must not change isolated fixture assumptions or
        # cause an unconfigured test to acquire a real provider/profile implicitly.
        PROCESSING_CONFIG_PATH="",
        VLM_MODEL_ID="",
        VLM_MODEL_VERSION="",
        LLM_MODEL_ID="",
        LLM_MODEL_VERSION="",
        QUERY_GROUNDING_BASE_URL="",
        QUERY_ENCODER_WARMUP_TIMEOUT_SECONDS="0",
        QUERY_TEXT_EMBEDDING_BASE_URL="",
        QUERY_VISUAL_EMBEDDING_BASE_URL="",
        QUERY_TEXT_EMBEDDING_MODEL_ID="",
        QUERY_VISUAL_EMBEDDING_MODEL_ID="",
        QUERY_TEXT_EMBEDDING_MODEL_VERSION="",
        QUERY_VISUAL_EMBEDDING_MODEL_VERSION="",
        QUERY_TEXT_EMBEDDING_SPACE="",
        QUERY_VISUAL_EMBEDDING_SPACE="",
        QUERY_CAPTION_COLLECTION="",
        QUERY_SUMMARY_COLLECTION="",
        QUERY_VISUAL_COLLECTION="",
        QUERY_TEXT_EMBEDDING_PREFIX="",
    )
    env["APP_IMAGE"] = env["COMPOSE_PROJECT_NAME"] + "-app:local"
    env["WORKER_IMAGE"] = env["COMPOSE_PROJECT_NAME"] + "-worker:local"
    env["FRONT_IMAGE"] = env["COMPOSE_PROJECT_NAME"] + "-front:local"
    # Ignore caller Compose routing overrides. Docker context/connection settings remain usable.
    for key in ("COMPOSE_FILE", "COMPOSE_PROFILES", "COMPOSE_ENV_FILES"):
        env.pop(key, None)
    return env


def isolated_config(config: dict) -> dict:
    """Keep infrastructure volumes, but publish no ports and mount no host source files."""
    for service in config["services"].values():
        service.pop("ports", None)
        service["volumes"] = [
            volume for volume in service.get("volumes", []) if volume["type"] == "volume"
        ]
    return config


def run(label: str, args: list[str], env: dict[str, str], *, timeout: int = 1200) -> None:
    print(f"\nRunning {label}", flush=True)
    subprocess.run(args, cwd=ROOT, env=env, check=True, timeout=timeout)


def main() -> int:
    if len(sys.argv) != 1:
        print(__doc__)
        return 2
    env = environment()
    project = env["COMPOSE_PROJECT_NAME"]
    base = ["docker", "compose", "--env-file", str(ROOT / ".env.example")]
    compose: list[str] = []
    started = False
    cleanup_ok = True
    result = 1
    try:
        run(
            "Docker engine check",
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            env,
            timeout=30,
        )
        with tempfile.TemporaryDirectory(prefix="recallcam-check-") as temporary:
            source = subprocess.run(
                [*base, "-f", str(ROOT / "compose.yaml"), "config", "--format", "json"],
                cwd=ROOT,
                env=env,
                capture_output=True,
                encoding="utf-8",
                check=True,
                timeout=30,
            )
            config = isolated_config(json.loads(source.stdout))
            path = Path(temporary) / "compose.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            compose = [*base, "--project-directory", str(ROOT), "-p", project, "-f", str(path)]
            try:
                run("isolated Compose validation", [*compose, "config", "--quiet"], env)
                started = True
                run(
                    "application image builds",
                    [*compose, "build", "backend", "worker", "front"],
                    env,
                )
                run(
                    "isolated stack startup",
                    [*compose, "up", "--no-build", "--wait", "--wait-timeout", "240"],
                    env,
                )
                backend = [*compose, "exec", "-T", "backend", "python", "-m"]
                cache_check = (
                    "import os,tempfile\nfrom pathlib import Path\n"
                    "assert os.geteuid() != 0\n"
                    "for key in ('HF_HOME', 'YOLO_CONFIG_DIR'):\n"
                    " p=Path(os.environ[key]); p.mkdir(parents=True, exist_ok=True)\n"
                    " tempfile.TemporaryFile(dir=p).close()\n"
                )
                run(
                    "worker image cache permissions without shared volumes",
                    [
                        "docker",
                        "run",
                        "--rm",
                        "--network",
                        "none",
                        env["WORKER_IMAGE"],
                        "python",
                        "-c",
                        cache_check,
                    ],
                    env,
                )
                run(
                    "worker shared cache permissions",
                    [*compose, "exec", "-T", "worker", "python", "-c", cache_check],
                    env,
                )
                run(
                    "worker CV/embedding runtime (offline random weights, no quality benchmark)",
                    [
                        "docker",
                        "run",
                        "--rm",
                        "--network",
                        "none",
                        "-e",
                        "HF_HUB_OFFLINE=1",
                        "-e",
                        "TRANSFORMERS_OFFLINE=1",
                        env["WORKER_IMAGE"],
                        "python",
                        "-m",
                        "recallcam_worker.runtime_check",
                    ],
                    env,
                )
                run(
                    "worker dependency consistency",
                    [*compose, "exec", "-T", "worker", "python", "-m", "pip", "check"],
                    env,
                )
                for service in ("backend", "migrate"):
                    run(
                        service + " lightweight runtime",
                        [
                            *compose,
                            "run",
                            "--rm",
                            "--no-deps",
                            service,
                            "python",
                            "-c",
                            "from importlib.util import find_spec; "
                            "assert find_spec('torch') is None; "
                            "assert find_spec('transformers') is None; "
                            "assert find_spec('ultralytics') is None; "
                            "assert find_spec('cv2') is None",
                        ],
                        env,
                    )
                for label, command in (
                    (
                        "Python lint",
                        ["ruff", "check", "backend", "worker", "shared", "tests", "scripts"],
                    ),
                    (
                        "Python formatting",
                        ["black", "--check", "backend", "worker", "shared", "tests", "scripts"],
                    ),
                    ("contract schema", ["recallcam_shared.contracts.export", "--check"]),
                    (
                        "container integration and storage round trip",
                        ["recallcam_shared.deployment_check", "--storage-roundtrip"],
                    ),
                ):
                    run(label, [*backend, *command], env)
                run(
                    "test database creation",
                    [
                        *compose,
                        "exec",
                        "-T",
                        "postgres",
                        "createdb",
                        "-U",
                        "recallcam_check",
                        "recallcam_test",
                    ],
                    env,
                )
                database = "postgresql+psycopg://recallcam_check:disposable-local-check@postgres:5432/recallcam_test"
                test = [
                    *compose,
                    "exec",
                    "-T",
                    "-e",
                    "DATABASE_URL=" + database,
                    "-e",
                    "RECALLCAM_TEST_DATABASE_URL=" + database,
                    "-e",
                    "RECALLCAM_TEST_REDIS_URL=redis://redis:6379/1",
                    "backend",
                    "python",
                    "-m",
                ]
                for label, command in (
                    ("test database migrations", ["alembic", "upgrade", "head"]),
                    ("database schema drift", ["alembic", "check"]),
                    ("Python unit and integration tests", ["pytest", "-q"]),
                ):
                    run(label, [*test, *command], env)
                run(
                    "frontend typecheck and production build",
                    [
                        *compose,
                        "run",
                        "--rm",
                        "--no-deps",
                        "-e",
                        "NODE_ENV=production",
                        "front",
                        "sh",
                        "-c",
                        "npm test && npm run typecheck && npm run build -- --webpack",
                    ],
                    env,
                )
                result = 0
            finally:
                if started:
                    try:
                        run(
                            "disposable stack cleanup",
                            [*compose, "down", "--volumes", "--remove-orphans"],
                            env,
                            timeout=120,
                        )
                    except (subprocess.SubprocessError, OSError):
                        cleanup_ok = False
                        print(
                            f"Cleanup failed. Inspect Docker project {project} "
                            "before removing its data."
                        )
                    if cleanup_ok:
                        subprocess.run(
                            [
                                "docker",
                                "image",
                                "rm",
                                env["APP_IMAGE"],
                                env["WORKER_IMAGE"],
                                env["FRONT_IMAGE"],
                            ],
                            cwd=ROOT,
                            env=env,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=30,
                            check=True,
                        )
    except (subprocess.SubprocessError, OSError, ValueError, KeyError) as error:
        result = 1
        print(
            f"\nLocal validation failed ({type(error).__name__}). See the preceding check output."
        )
    except KeyboardInterrupt:
        print("\nLocal validation interrupted.")
        result = 130
    if result == 0 and cleanup_ok:
        print("\nPASS Local validation pipeline. Inference and model quality need separate checks.")
        return 0
    print("\nFAIL Local validation pipeline.")
    return result or 1


if __name__ == "__main__":
    raise SystemExit(main())
