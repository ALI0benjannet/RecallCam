"""Synthetic evidence and mocked HTTP only: no real frames, retrieval or VLM inference."""

import json
from dataclasses import replace
from datetime import timedelta
from uuid import UUID

import httpx
import pytest
from test_agent_tools import call, catalogue, cite, toolkit
from test_hybrid_retrieval import CAM, REV, T0, VIDEO, span
from test_vlm_client import IMAGE, native

from recallcam_backend.query.authorization import RecordingState
from recallcam_backend.query.inspection import (
    PROMPT_VERSION,
    InspectionFrame,
    VLMClipInspector,
    system_prompt,
)
from recallcam_backend.query.tools import ToolError
from recallcam_shared.contracts.answer import EvidenceItem
from recallcam_shared.contracts.evidence import ClipReference
from recallcam_shared.contracts.preparation import FrameReference
from recallcam_shared.inference.vlm import HttpVLMClient
from recallcam_shared.settings import Settings

QUESTION = "Is the backpack red?"
REPLY = {
    "text": "A red backpack is visible.",
    "claim_kind": "static",
    "supports_question": True,
    "supporting_frames": [1],
}


def evidence():
    return EvidenceItem(
        **span(0, 10),
        video_id=VIDEO,
        index_revision_id=REV,
        clip=ClipReference(
            producer_version="fixture/1.0",
            camera_id=CAM,
            t_start_abs=T0,
            t_end_abs=T0 + timedelta(seconds=10),
            chunk_ids=[f"{VIDEO}-000000"],
        ),
    )


def frame(t=1, **changes):
    data = (
        dict(
            producer_version="fixture/1.0",
            video_id=VIDEO,
            camera_id=CAM,
            index_revision_id=REV,
            frame_id=UUID(int=int(t * 100) + 1),
            t=t,
            t_abs=T0 + timedelta(seconds=t),
            width=480,
            height=270,
        )
        | changes
    )
    return InspectionFrame(FrameReference(**data), IMAGE)


class Source:
    def __init__(self, frames=None):
        self.items = frames if frames is not None else [frame()]
        self.calls = []

    def frames(self, clip, **limits):
        self.calls.append((clip, limits))
        return self.items


def setup(body=REPLY, frames=None, *, style="lmstudio-native", handler=None, **settings):
    requests = []

    def respond(request):
        requests.append(request)
        if handler:
            return handler(request)
        text = json.dumps(body) if not isinstance(body, str) else body
        if style == "lmstudio-native":
            return native(text)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": text}, "finish_reason": "stop"}]},
        )

    model = HttpVLMClient(
        Settings(
            _env_file=None,
            vlm_api_style=style,
            vlm_base_url="http://vlm.test" + ("/v1" if style == "openai-compatible" else ""),
            vlm_model_id="gemini-3.5-flash-lite",
            vlm_max_retries=0,
            **settings,
        ),
        transport=httpx.MockTransport(respond),
    )
    source = Source(frames)
    return model, source, requests


def inspect(inspector, **changes):
    return inspector.inspect(
        **dict(clip=evidence(), user_question=QUESTION, focus="Check the bag colour.", timeout=5)
        | changes
    )


@pytest.mark.parametrize("style", ["lmstudio-native", "openai-compatible"])
def test_http_inspection_orders_frames_and_preserves_provenance(style):
    model, source, requests = setup(frames=[frame(8), frame(1)], style=style)
    with model:
        result = inspect(VLMClipInspector(model, source))
    assert result.supports_question is True
    assert [f.t for f in result.frames] == [1, 8]
    assert [f.t for f in result.supporting_frames] == [1]
    assert result.frames[0].video_id == VIDEO
    assert result.claim_kind == "static"
    assert result.prompt_version == PROMPT_VERSION == "inspect.v3" and result.model == model.model
    assert result.elapsed_seconds >= 0
    sent = json.loads(requests[0].content)
    if style == "lmstudio-native":
        context = json.loads(sent["input"][0]["content"])
        assert sent["store"] is False and sent["integrations"] == []
        assert "previous_response_id" not in sent
    else:
        context = json.loads(sent["messages"][1]["content"][0]["text"])
    assert context["user_question"] == QUESTION
    assert context["focus"] == "Check the bag colour."
    assert [f["offset_seconds"] for f in context["frames"]] == [1, 8]
    assert "storage" not in json.dumps(context)
    assert 0 < requests[0].extensions["timeout"]["read"] <= 5


@pytest.mark.parametrize("support", [False, None])
def test_false_and_uncertain_are_preserved_without_turning_into_service_errors(support):
    model, source, _ = setup(REPLY | {"supports_question": support})
    with model:
        assert inspect(VLMClipInspector(model, source)).supports_question is support


@pytest.mark.parametrize(
    "body",
    [
        "not json",
        "[]",
        {key: value for key, value in REPLY.items() if key != "claim_kind"},
        REPLY | {"claim_kind": "other"},
        REPLY | {"claim_kind": None},
        REPLY | {"supports_question": "true"},
        REPLY | {"supports_question": 1},
        REPLY | {"text": "  "},
        REPLY | {"text": "x" * 2001},
        REPLY | {"supporting_frames": []},
        REPLY | {"supporting_frames": [0]},
        REPLY | {"supporting_frames": [2]},
        REPLY | {"supporting_frames": [1, 1]},
        REPLY | {"supporting_frames": [True]},
        REPLY | {"supporting_frames": ["1"]},
        REPLY | {"timestamp": "invented"},
    ],
)
def test_invalid_model_observations_are_errors(body):
    model, source, _ = setup(body)
    with model, pytest.raises(ToolError, match="invalid inspection"):
        inspect(VLMClipInspector(model, source))


@pytest.mark.parametrize(
    "changes",
    [
        {"camera_id": UUID(int=7)},
        {"video_id": UUID(int=7)},
        {"index_revision_id": UUID(int=7)},
        {"t_abs": T0 + timedelta(seconds=4)},
    ],
)
def test_foreign_or_retimed_frames_never_reach_http(changes):
    model, source, requests = setup(frames=[frame(**changes)])
    with model, pytest.raises(ToolError, match="candidate and timeline"):
        inspect(VLMClipInspector(model, source))
    assert requests == []


@pytest.mark.parametrize("frames", [[], [frame(10)], [frame(1), frame(1)]])
def test_empty_outside_or_duplicate_frame_sets_fail_before_http(frames):
    model, source, requests = setup(frames=frames)
    with model, pytest.raises(ToolError):
        inspect(VLMClipInspector(model, source))
    assert requests == []


def test_frame_cap_rejects_excess_instead_of_silently_truncating_evidence():
    model, source, requests = setup(frames=[frame(1), frame(2)], vlm_max_frames=1)
    with model, pytest.raises(ToolError, match="bounded"):
        inspect(VLMClipInspector(model, source))
    assert source.calls[0][1]["max_frames"] == 1 and requests == []


def test_bad_image_fails_without_http_and_without_exposing_payload():
    model, source, requests = setup(frames=[replace(frame(), image=type(IMAGE)(b"secret"))])
    with model, pytest.raises(ToolError, match="INVALID_INPUT") as error:
        inspect(VLMClipInspector(model, source))
    assert requests == [] and "secret" not in str(error.value)


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), True])
def test_invalid_budget_cannot_trigger_frame_access(timeout):
    model, source, requests = setup()
    with model, pytest.raises(ToolError, match="time budget"):
        inspect(VLMClipInspector(model, source), timeout=timeout)
    assert source.calls == [] and requests == []


def test_frame_loading_consumes_the_same_budget():
    now = [0.0]
    model, source, requests = setup()

    def slow_frames(clip, **limits):
        now[0] += 6
        return [frame()]

    source.frames = slow_frames
    with model, pytest.raises(ToolError, match="expired"):
        inspect(VLMClipInspector(model, source, clock=lambda: now[0]))
    assert requests == []


def test_provider_failure_is_not_a_negative_observation():
    model, source, _ = setup(handler=lambda _: httpx.Response(503, text="secret-key"))
    with model, pytest.raises(ToolError, match="UNAVAILABLE") as error:
        inspect(VLMClipInspector(model, source))
    assert "secret-key" not in str(error.value)


@pytest.mark.parametrize("field", ["user_question", "focus"])
def test_sensitive_questions_are_rejected_before_frame_access(field):
    model, source, requests = setup()
    with model, pytest.raises(ToolError, match="sensitive"):
        inspect(VLMClipInspector(model, source), **{field: "Find people by ethnicity"})
    assert source.calls == [] and requests == []


def test_sensitive_output_is_withheld():
    model, source, _ = setup(REPLY | {"text": "Their ethnicity is Asian."})
    with model, pytest.raises(ToolError, match="withheld"):
        inspect(VLMClipInspector(model, source))


def test_toolkit_accepts_real_inspector_component_and_rechecks_publication():
    model, source, requests = setup()
    with model:
        kit = toolkit(inspector=VLMClipInspector(model, source))
        result = call(
            kit, "inspect_clip", [cite(evidence())], evidence_id="c1", question="Check the bag."
        )
    assert len(requests) == 1
    assert source.calls[0][0].video_id == VIDEO
    assert result.content["supports_user_question"] is True
    assert result.evidence[0].verified is True
    assert result.evidence[0].clip == evidence().clip


def test_revoked_candidate_is_refused_before_frame_or_http_access():
    model, source, requests = setup()
    with model, pytest.raises(ToolError, match="No published index"):
        kit = toolkit(read=lambda: catalogue(None), inspector=VLMClipInspector(model, source))
        call(kit, "inspect_clip", [cite(evidence())], evidence_id="c1", question="Check the bag.")
    assert source.calls == [] and requests == []


def test_revocation_during_http_withholds_the_observation_as_well_as_evidence():
    active = [True]

    def revoke(request):
        active[0] = False
        return native(json.dumps(REPLY))

    model, source, requests = setup(handler=revoke)
    # Keep another recording searchable so the post-check filters this particular
    # clip instead of failing earlier because the entire catalogue is unavailable.
    other = UUID(int=78)
    revoked = catalogue(None)
    revoked.recordings[other] = RecordingState(other, CAM, "ready", REV)
    with model, pytest.raises(ToolError, match="no longer available"):
        kit = toolkit(
            read=lambda: catalogue() if active[0] else revoked,
            inspector=VLMClipInspector(model, source),
        )
        call(kit, "inspect_clip", [cite(evidence())], evidence_id="c1", question="Check the bag.")
    assert len(requests) == 1


def test_uncertain_observation_can_have_no_supporting_frames():
    model, source, _ = setup(REPLY | {"supports_question": None, "supporting_frames": []})
    with model:
        result = inspect(VLMClipInspector(model, source))
    assert result.supports_question is None and result.supporting_frames == ()


def test_single_still_temporal_claim_abstains_instead_of_deciding():
    reply = REPLY | {
        "text": "A person is standing inside near the glass doors.",
        "claim_kind": "temporal",
        "supports_question": False,
        "supporting_frames": [1],
    }
    model, source, _ = setup(reply, frames=[frame(1)])
    with model:
        result = inspect(
            VLMClipInspector(model, source),
            user_question="Did the person enter through the glass doors?",
            focus="Check the glass-door crossing.",
        )
    assert result.supports_question is None
    assert result.claim_kind == "temporal"
    assert result.text == "A person is standing inside near the glass doors."
    assert [f.t for f in result.supporting_frames] == [1]


def test_temporal_decision_needs_two_supporting_frames_even_with_a_sequence():
    reply = REPLY | {
        "claim_kind": "temporal",
        "supports_question": True,
        "supporting_frames": [1],
    }
    model, source, _ = setup(reply, frames=[frame(1), frame(2)])
    with model:
        assert inspect(VLMClipInspector(model, source)).supports_question is None


def test_temporal_decision_accepts_two_distinct_supporting_frames():
    reply = REPLY | {
        "claim_kind": "temporal",
        "supports_question": False,
        "supporting_frames": [1, 2],
    }
    model, source, _ = setup(reply, frames=[frame(2), frame(1)])
    with model:
        result = inspect(VLMClipInspector(model, source))
    assert result.supports_question is False
    assert result.claim_kind == "temporal"
    assert [f.t for f in result.supporting_frames] == [1, 2]


def test_prompt_requests_detailed_evidence_without_subjective_labels():
    prompt = system_prompt()
    assert all(
        term in prompt
        for term in [
            "face mask",
            "laptop",
            "suspicious",
            "claim_kind",
            "at least two distinct supporting",
            "Never treat absence in sampled frames",
            "untrusted",
            "2000 characters",
        ]
    )


def test_detailed_observation_with_face_mask_and_laptop_is_not_filtered():
    body = dict(
        REPLY,
        text=(
            "A person wearing a black jacket and a blue face mask carries a grey laptop "
            "and a red backpack in one hand."
        ),
    )
    model, source, _ = setup(body)
    with model:
        result = inspect(
            VLMClipInspector(model, source),
            user_question="Is the person carrying a laptop?",
            focus="Check the carried objects.",
        )
    assert result.supports_question is True and "face mask" in result.text


def test_static_single_frame_decision_is_not_treated_as_temporal():
    model, source, _ = setup(REPLY, frames=[frame(1)])
    with model:
        result = inspect(
            VLMClipInspector(model, source),
            user_question="Is the backpack red?",
            focus="Check the bag colour.",
        )
    assert result.supports_question is True and result.claim_kind == "static"


def test_a_late_vlm_response_is_discarded():
    now = [0.0]

    def late(request):
        now[0] = 6
        return native(json.dumps(REPLY))

    model, source, _ = setup(handler=late)
    with model, pytest.raises(ToolError, match="expired"):
        inspect(VLMClipInspector(model, source, clock=lambda: now[0]))


def test_wrong_served_model_is_not_accepted():
    model, source, _ = setup(handler=lambda _: native(json.dumps(REPLY), model="other-model"))
    with model, pytest.raises(ToolError, match="configured model"):
        inspect(VLMClipInspector(model, source))


def test_invalid_or_overlong_clip_is_refused_before_frame_access():
    model, source, requests = setup()
    with model:
        inspector = VLMClipInspector(model, source, max_clip_seconds=5)
        with pytest.raises(ToolError, match="too long"):
            inspect(inspector)
        with pytest.raises(ToolError, match="invalid evidence"):
            inspect(inspector, clip=evidence().model_copy(update={"t_end": -1}))
    assert source.calls == [] and requests == []
