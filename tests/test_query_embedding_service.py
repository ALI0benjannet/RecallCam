"""HTTP serving/consumer tests with synthetic vectors; no model downloads or providers."""

import json
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from recallcam_backend.query.http_adapters import HttpQueryEncoder
from recallcam_backend.query.tools.base import ToolError
from recallcam_shared.embeddings.service import create_app, model_settings
from recallcam_shared.settings import Settings


@pytest.fixture
def settings(tmp_path):
    model = {
        "model_id": "fixture-encoder",
        "model_version": "fixture-revision",
        "embedding_space": "fixture-space",
        "dimensions": 2,
    }
    profile = json.loads(Path("configs/processing.baseline.json").read_text())
    profile.update(text_embedding_model=model, visual_embedding_model=model)
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(profile))
    return Settings(
        _env_file=None,
        query_embedding_profile_path=path,
        query_text_embedding_model_id=model["model_id"],
        query_text_embedding_model_version=model["model_version"],
        query_text_embedding_space=model["embedding_space"],
        query_text_embedding_dimensions=2,
        query_text_embedding_api_key="fixture-secret",
        query_visual_embedding_model_id=model["model_id"],
        query_visual_embedding_model_version=model["model_version"],
        query_visual_embedding_space=model["embedding_space"],
        query_visual_embedding_dimensions=2,
        query_visual_embedding_api_key="fixture-secret",
    )


class Encoder:
    model = "fixture-encoder"
    model_version = "fixture-revision"
    embedding_space = "fixture-space"
    dimensions = 2

    def __init__(self):
        self.inputs = []

    def encode(self, texts):
        self.inputs.append(texts)
        return [[3.0, 4.0] for _ in texts]


AUTH = {"Authorization": "Bearer fixture-secret"}
BODY = {"model": "fixture-encoder", "input": ["query: a backpack"]}


@pytest.mark.parametrize("role", ["text", "visual"])
def test_lazy_service_to_http_query_client_preserves_space_and_prefix(settings, role):
    config = settings.model_copy(update={"query_embedding_role": role})
    encoder = Encoder()
    loader = Mock(return_value=encoder)
    with TestClient(create_app(config, loader=loader)) as api:
        assert api.get("/health/live").status_code == 200
        assert api.get("/health/ready", headers=AUTH).status_code == 503
        assert (
            api.get("/v1/models", headers=AUTH).json()["data"][0]["model_version"]
            == encoder.model_version
        )
        loader.assert_not_called()

        def transport(request):
            reply = api.post(request.url.path, content=request.content, headers=AUTH)
            return httpx.Response(reply.status_code, json=reply.json())

        with httpx.Client(transport=httpx.MockTransport(transport)) as client:
            remote = HttpQueryEncoder(
                client,
                "http://encoder/v1",
                encoder.model,
                encoder.embedding_space,
                2,
                prefix="query: " if role == "text" else "",
                model_version=encoder.model_version,
            )
            for _ in range(2):
                assert remote.encode(["a backpack", "un sac à dos"]) == [[0.6, 0.8], [0.6, 0.8]]
        loader.assert_called_once()
        assert encoder.inputs == [["a backpack", "un sac à dos"]] * 2
        assert api.get("/health/ready", headers=AUTH).status_code == 200


@pytest.mark.parametrize(
    "body,status",
    [
        ({**BODY, "model": "other-model"}, 404),
        ({**BODY, "dimensions": 3}, 422),
        ({**BODY, "input": []}, 422),
        ({**BODY, "input": ["x"] * 17}, 422),
        ({**BODY, "input": " "}, 422),
        ({**BODY, "input": "x" * 4097}, 422),
        ({**BODY, "input": [1]}, 422),
        ({**BODY, "encoding_format": "base64"}, 422),
    ],
)
def test_invalid_requests_never_load_weights(settings, body, status):
    loader = Mock()
    with TestClient(create_app(settings, loader=loader)) as api:
        assert api.post("/v1/embeddings", json=body, headers=AUTH).status_code == status
        assert api.post("/v1/embeddings", json=BODY).status_code == 401
        assert api.post("/v1/embeddings", content="x" * 131073, headers=AUTH).status_code == 413
    loader.assert_not_called()


def test_failed_loading_and_busy_service_are_not_empty_embeddings(settings, caplog):
    loader = Mock(side_effect=OSError("secret-provider-token"))
    app = create_app(settings, loader=loader)
    with TestClient(app) as api:
        reply = api.post("/v1/embeddings", json=BODY, headers=AUTH)
        assert reply.status_code == 503
        assert "secret-provider-token" not in reply.text + caplog.text
        assert api.get("/health/ready", headers=AUTH).status_code == 503
        service = app.state.encoder_service
        with service.lock:
            reply = api.post("/v1/embeddings", json=BODY, headers=AUTH)
            assert reply.status_code == 429 and reply.headers["Retry-After"] == "1"


@pytest.mark.parametrize(
    "attribute,value",
    [
        ("model_version", "another-revision"),
        ("embedding_space", "another-space"),
        ("dimensions", 3),
    ],
)
def test_loader_must_match_pinned_index_encoder(settings, attribute, value):
    encoder = Encoder()
    setattr(encoder, attribute, value)
    with TestClient(create_app(settings, loader=lambda *_: encoder)) as api:
        assert api.post("/v1/embeddings", json=BODY, headers=AUTH).status_code == 503


def test_deployment_mismatch_fails_before_serving(settings):
    wrong = settings.model_copy(update={"query_text_embedding_model_version": "different"})
    with pytest.raises(ValueError, match="differs from profile"):
        model_settings(wrong)


def test_http_consumer_refuses_wrong_service_provenance():
    reply = {
        "model": "fixture-encoder",
        "model_version": "wrong",
        "embedding_space": "space",
        "dimensions": 2,
        "data": [{"index": 0, "embedding": [1.0, 0.0]}],
    }
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=reply))
    ) as c:
        encoder = HttpQueryEncoder(
            c, "http://encoder/v1", "fixture-encoder", "space", 2, model_version="expected"
        )
        with pytest.raises(ToolError, match="incompatible"):
            encoder.encode(["a backpack"])
