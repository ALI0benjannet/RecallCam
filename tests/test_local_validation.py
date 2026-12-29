"""Guard the local runner's separation from a developer's application and source files."""

import runpy
from pathlib import Path

RUNNER = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "check.py"))


def test_personal_configuration_cannot_redirect_test_services(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://private-host/production")
    monkeypatch.setenv("S3_ENDPOINT_URL", "https://private-storage.example")
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "recallcam")
    monkeypatch.setenv("COMPOSE_FILE", "personal-compose.yaml")
    monkeypatch.setenv("LLM_API_KEY", "private-key")
    monkeypatch.setenv("DOCKER_CONTEXT", "desktop-linux")
    monkeypatch.setenv("WORKER_IMAGE", "private-worker:dev")
    env = RUNNER["environment"]()
    assert env["COMPOSE_PROJECT_NAME"].startswith("recallcam-check-")
    assert "@postgres:5432/recallcam_check" in env["DATABASE_URL"]
    assert env["S3_ENDPOINT_URL"] == "http://object-storage:9000"
    assert env["LLM_API_KEY"] == ""
    assert env["PROCESSING_CONFIG_PATH"] == ""
    assert env["VLM_MODEL_ID"] == env["LLM_MODEL_ID"] == ""
    assert env["QUERY_TEXT_EMBEDDING_BASE_URL"] == env["QUERY_VISUAL_EMBEDDING_BASE_URL"] == ""
    assert env["QUERY_TEXT_EMBEDDING_MODEL_VERSION"] == ""
    assert env["QUERY_ENCODER_WARMUP_TIMEOUT_SECONDS"] == "0"
    assert "COMPOSE_FILE" not in env
    assert env["DOCKER_CONTEXT"] == "desktop-linux"
    assert env["APP_IMAGE"].startswith(env["COMPOSE_PROJECT_NAME"])
    assert env["WORKER_IMAGE"].startswith(env["COMPOSE_PROJECT_NAME"])
    assert env["WORKER_IMAGE"] != env["APP_IMAGE"]
    assert RUNNER["environment"]()["COMPOSE_PROJECT_NAME"] != env["COMPOSE_PROJECT_NAME"]


def test_isolation_removes_published_ports_and_host_mounts():
    named = {"type": "volume", "source": "app_data", "target": "/app/data"}
    config = {
        "services": {
            "front": {
                "ports": [{"published": "3000"}],
                "volumes": [{"type": "bind", "source": "./front/src", "target": "/app/src"}, named],
            },
            "postgres": {"ports": [{"published": "5432"}]},
        }
    }
    isolated = RUNNER["isolated_config"](config)
    assert all("ports" not in service for service in isolated["services"].values())
    assert isolated["services"]["front"]["volumes"] == [named]


def test_full_is_the_default_and_cannot_be_mixed_with_scopes():
    import pytest

    parse = RUNNER["parse_args"]
    for argv in ([], ["full"], ["--full"]):
        request = parse(argv)
        assert request.full
        assert set(request.scopes) == {"backend", "worker", "front"}
    for argv in (["full", "backend"], ["--worker", "--full"], ["unrecognized"]):
        with pytest.raises(SystemExit) as error:
            parse(argv)
        assert error.value.code == 2


def test_service_selection_includes_cross_service_tests_once(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    for name, code in {
        "api": "from recallcam_backend.routes import cameras",
        "worker": "import recallcam_worker.pipeline",
        "both": "from recallcam_backend import api\ndef load():\n    import recallcam_worker",
        "shared": "from recallcam_shared import settings",
    }.items():
        (tests / f"test_{name}.py").write_text(code, encoding="utf-8")
    select = RUNNER["service_tests"]
    assert select(["backend"], tmp_path) == ["tests/test_api.py", "tests/test_both.py"]
    assert select(["worker"], tmp_path) == ["tests/test_both.py", "tests/test_worker.py"]
    assert select(["backend", "worker"], tmp_path) == [
        "tests/test_api.py",
        "tests/test_both.py",
        "tests/test_worker.py",
    ]


def test_scopes_build_start_and_remove_only_selected_services(monkeypatch):
    import json
    from types import SimpleNamespace

    steps = []
    removed = []
    globals_ = RUNNER["main"].__globals__

    def step(label, args, env, **kwargs):
        steps.append(args)

    def command(args, **kwargs):
        if "config" in args:
            return SimpleNamespace(stdout=json.dumps({"services": {"migrate": {}}}))
        assert args[:3] == ["docker", "image", "rm"]
        removed.extend(arg.split("-")[-1] for arg in args[3:])

    monkeypatch.setitem(globals_, "run", step)
    monkeypatch.setitem(globals_, "service_tests", lambda scopes: ["tests/test_selected.py"])
    monkeypatch.setattr(globals_["subprocess"], "run", command)

    for args, expected in [
        (["frontend"], ["front"]),
        (["--backend"], ["backend"]),
        (["worker"], ["worker"]),
        (["--front", "worker", "--worker"], ["worker", "front"]),
        (["worker", "backend"], ["backend", "worker"]),
        (["full"], ["backend", "worker", "front"]),
    ]:
        steps.clear()
        removed.clear()
        assert RUNNER["main"](args) == 0
        build = next(cmd for cmd in steps if "build" in cmd)
        assert build[build.index("build") + 1 :] == expected
        assert len(removed) == len(expected)
        up = [cmd for cmd in steps if "up" in cmd]
        targets = [s for s in expected if s != "front"]
        if targets:
            assert len(up) == 1
            assert up[0][up[0].index("240") + 1 :] == ([] if args == ["full"] else targets)
            pytest_step = next(cmd for cmd in steps if "pytest" in cmd)
            assert pytest_step[pytest_step.index("pytest") + 2 :] == (
                [] if args == ["full"] else ["tests/test_selected.py"]
            )
            assert targets[0] in pytest_step
        else:
            assert not up and not any("pytest" in cmd for cmd in steps)
        assert any("npm test" in cmd[-1] and "--no-deps" in cmd for cmd in steps) == (
            "front" in expected
        )
        assert any("recallcam_shared.deployment_check" in cmd for cmd in steps) == (
            args == ["full"]
        )
        assert "down" in steps[-1] and "--volumes" in steps[-1]
