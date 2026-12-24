"""Guard the local runner's separation from a developer's application and source files."""

import runpy
from pathlib import Path

RUNNER = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "check.py"))


def test_personal_configuration_cannot_redirect_test_services(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://private-host/production")
    monkeypatch.setenv("S3_ENDPOINT_URL", "https://private-storage.example")
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "recallcam")
    monkeypatch.setenv("COMPOSE_FILE", "personal-compose.yaml")
    monkeypatch.setenv("VLM_API_KEY", "private-key")
    monkeypatch.setenv("DOCKER_CONTEXT", "desktop-linux")
    monkeypatch.setenv("WORKER_IMAGE", "private-worker:dev")
    env = RUNNER["environment"]()
    assert env["COMPOSE_PROJECT_NAME"].startswith("recallcam-check-")
    assert "@postgres:5432/recallcam_check" in env["DATABASE_URL"]
    assert env["S3_ENDPOINT_URL"] == "http://object-storage:9000"
    assert env["VLM_API_KEY"] == ""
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
