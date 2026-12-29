import asyncio
from unittest.mock import MagicMock
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from recallcam_backend.main import create_app
from recallcam_backend.security import TokenService
from recallcam_shared.database.models import User
from recallcam_shared.settings import Settings


def test_model_endpoint_and_id_are_environment_configuration(monkeypatch):
    monkeypatch.setenv("VLM_BASE_URL", "http://model-server.example:1235")
    monkeypatch.setenv("VLM_MODEL_ID", "deployment-specific-model")
    monkeypatch.setenv("VLM_API_KEY", "test-only-secret")
    settings = Settings(_env_file=None)
    assert str(settings.vlm_base_url) == "http://model-server.example:1235/"
    assert settings.vlm_model_id == "deployment-specific-model"
    assert "test-only-secret" not in repr(settings)


def test_sequential_profile_rejects_accidental_parallel_jobs():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, indexing_concurrency=2)


def test_api_is_live_without_claiming_query_implementation():
    async def check():
        settings = Settings(
            _env_file=None, jwt_signing_key="test-only-key-for-query-authentication"
        )
        app = create_app(settings)
        user = User(user_id=uuid4(), role="operator", is_active=True, auth_version=1)
        app.state.session_factory = MagicMock()
        app.state.session_factory.return_value.__enter__.return_value.get.return_value = user
        app.state.tokens = TokenService(settings)
        token, _ = app.state.tokens.create(user)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.get("/health/live")).json()["status"] == "ok"
            body = {"question": "When did someone enter?", "purpose": "Test"}
            assert (await client.post("/api/queries", json=body)).status_code == 401
            result = await client.post(
                "/api/queries", json=body, headers={"Authorization": f"Bearer {token}"}
            )
            assert result.status_code == 503

    asyncio.run(check())
