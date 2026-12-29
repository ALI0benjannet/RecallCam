"""Run RecallCam's local validation pipeline using Docker Compose and disposable data.

Run python scripts/check.py [front] [backend] [worker] or use full for the complete gate.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import secrets
import subprocess
import sys
import tempfile
from collections import deque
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


SERVICES = ("backend", "worker", "front")
IMAGE_KEYS = {"backend": "APP_IMAGE", "worker": "WORKER_IMAGE", "front": "FRONT_IMAGE"}


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "scopes",
        nargs="*",
        metavar="SCOPE",
        help="front (or frontend), backend, worker, or full (default)",
    )
    for name in (*SERVICES, "full"):
        flags = ["--front", "--frontend"] if name == "front" else ["--" + name]
        parser.add_argument(
            *flags, action="append_const", dest="flags", const=name, help=f"Run {name} checks"
        )
    parser.add_argument("--verbose", action="store_true", help="Show all subprocess logs")
    options = parser.parse_intermixed_args(argv)
    names = {"front" if s == "frontend" else s for s in options.scopes}
    names.update(options.flags or [])
    if invalid := names.difference(SERVICES, {"full"}):
        parser.error("Unknown scope: " + ", ".join(sorted(invalid)))
    if "full" in names and len(names) > 1:
        parser.error("Use full alone, or combine individual services.")
    options.full = not names or names == {"full"}
    options.scopes = [s for s in SERVICES if options.full or s in names]
    return options


def service_tests(scopes: list[str], root: Path = ROOT) -> list[str]:
    """Select before pytest collection. Include cross-service modules once in either scope."""
    paths = []
    matched = set()
    for path in sorted((root / "tests").rglob("test_*.py")):
        modules = set()
        for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
            if isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module.split(".")[0])
            elif isinstance(node, ast.Import):
                modules.update(alias.name.split(".")[0] for alias in node.names)
        owners = {s for s in scopes if "recallcam_" + s in modules}
        if owners:
            matched.update(owners)
            paths.append(path.relative_to(root).as_posix())
    if missing := set(scopes) - matched:
        raise ValueError("No test modules for " + ", ".join(sorted(missing)))
    return paths


def run(label: str, args: list[str], env: dict[str, str], *, timeout: int = 1200) -> None:
    print(f"Running {label}", flush=True)
    if env.get("RECALLCAM_CHECK_VERBOSE") == "1":
        subprocess.run(args, cwd=ROOT, env=env, check=True, timeout=timeout)
        return
    # Stream to disk, never accumulate an entire image build or test run in memory.
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as log:
        try:
            subprocess.run(
                args,
                cwd=ROOT,
                env=env,
                check=True,
                timeout=timeout,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        except subprocess.SubprocessError:
            log.seek(0)
            print("".join(deque(log, maxlen=20))[-3000:], flush=True)
            raise
        if "tests" in label:
            log.seek(0)
            for line in log:
                if " passed" in line or line.startswith("# pass "):
                    print(line.strip()[:160], flush=True)


def worker_checks(compose: list[str], env: dict[str, str]) -> None:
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


def lightweight_checks(compose: list[str], env: dict[str, str]) -> None:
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


def python_checks(compose: list[str], env: dict[str, str], scopes: list[str], full: bool) -> None:
    # Keep the full gate on the original lightweight backend test runtime.
    service = "backend" if "backend" in scopes else "worker"
    python = [*compose, "exec", "-T", service, "python", "-m"]
    selected = [] if full else service_tests(scopes)
    paths = ["backend", "worker", "shared", "tests", "scripts"] if full else [*scopes, *selected]
    run("Python lint", [*python, "ruff", "check", *paths], env)
    run("Python formatting", [*python, "black", "--check", *paths], env)
    if full:
        run("contract schema", [*python, "recallcam_shared.contracts.export", "--check"], env)
        run(
            "container integration and storage round trip",
            [*python, "recallcam_shared.deployment_check", "--storage-roundtrip"],
            env,
        )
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
    database = (
        "postgresql+psycopg://recallcam_check:disposable-local-check@postgres:5432/recallcam_test"
    )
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
        "-e",
        "RECALLCAM_TEST_DISPOSABLE_STACK=1",
        service,
        "python",
        "-m",
    ]
    for label, command in (
        ("test database migrations", ["alembic", "upgrade", "head"]),
        ("database schema drift", ["alembic", "check"]),
        ("Python unit and integration tests", ["pytest", "-q", *selected]),
    ):
        run(label, [*test, *command], env)


def frontend_checks(compose: list[str], env: dict[str, str]) -> None:
    run(
        "frontend tests, typecheck and production build",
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


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    full = args.full
    scopes = args.scopes
    python_services = [s for s in scopes if s != "front"]
    env = environment()
    env["RECALLCAM_CHECK_VERBOSE"] = "1" if args.verbose else "0"
    images = [env[IMAGE_KEYS[s]] for s in scopes]
    project = env["COMPOSE_PROJECT_NAME"]
    base = ["docker", "compose", "--env-file", str(ROOT / ".env.example")]
    compose: list[str] = []
    started = False
    cleanup_ok = True
    result = 1
    try:
        if full:
            run("agent context", [sys.executable, "scripts/context.py", "check"], env)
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
            if python_services == ["worker"]:
                # The worker image contains the application layer and Alembic.
                # Reuse it for the required migration without building a backend image.
                config["services"]["migrate"]["image"] = env["WORKER_IMAGE"]
                config["services"]["migrate"].pop("build", None)
            path = Path(temporary) / "compose.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            compose = [*base, "--project-directory", str(ROOT), "-p", project, "-f", str(path)]
            try:
                run("isolated Compose validation", [*compose, "config", "--quiet"], env)
                started = True
                run("image builds: " + ", ".join(scopes), [*compose, "build", *scopes], env)
                if python_services:
                    # The full gate starts every configured service. Scoped runs ask Compose
                    # only for the selected services and their declared infrastructure.
                    targets = [] if full else python_services
                    run(
                        "isolated stack startup",
                        [*compose, "up", "--no-build", "--wait", "--wait-timeout", "240", *targets],
                        env,
                    )
                if "worker" in scopes:
                    worker_checks(compose, env)
                if "backend" in scopes:
                    lightweight_checks(compose, env)
                if python_services:
                    python_checks(compose, env, python_services, full)
                if "front" in scopes:
                    frontend_checks(compose, env)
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
                                *images,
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
        print(f"\nLocal validation failed ({type(error).__name__}). See the failed step above.")
    except KeyboardInterrupt:
        print("\nLocal validation interrupted.")
        result = 130
    if result == 0 and cleanup_ok:
        if full:
            print("\nPASS Full local validation. Inference and model quality need separate checks.")
        else:
            print(f"\nPASS Scoped checks ({', '.join(scopes)}). Full gate required before merge.")
        return 0
    print("\nFAIL Local validation pipeline.")
    return result or 1


if __name__ == "__main__":
    raise SystemExit(main())
