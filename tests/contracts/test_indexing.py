"""Contract-only checks; no live model or index is exercised."""

from copy import deepcopy
from uuid import UUID

import pytest
from pydantic import ValidationError

from recallcam_shared.contracts.captions import Caption, CaptionRequest
from recallcam_shared.contracts.embeddings import EmbeddingReference
from recallcam_shared.contracts.export import SCHEMA_PATH, schema_bundle, schema_text
from recallcam_shared.contracts.indexing import (
    IndexChecks,
    IndexedChunk,
    IndexPayload,
    IndexValidationResult,
)
from recallcam_shared.contracts.summaries import Summary

VIDEO = "11111111-1111-4111-8111-111111111111"
CAMERA = "22222222-2222-4222-8222-222222222222"
REVISION = "33333333-3333-4333-8333-333333333333"
FRAME = "44444444-4444-4444-8444-444444444444"
CAPTION = "55555555-5555-4555-8555-555555555555"
OTHER = "66666666-6666-4666-8666-666666666666"
CHUNK = f"{VIDEO}-000000"
BASE = dict(
    producer_version="fixture/1.0",
    video_id=VIDEO,
    camera_id=CAMERA,
    index_revision_id=REVISION,
    t_start=0,
    t_end=10,
    t_start_abs="2026-12-17T10:00:00+01:00",
    t_end_abs="2026-12-17T10:00:10+01:00",
)


def caption_data():
    return dict(
        **BASE,
        caption_id=CAPTION,
        chunk_id=CHUNK,
        text="A person walks.",
        source_frame_ids=[FRAME],
        model="fixture-vlm",
        model_version="1",
        prompt_version="1",
    )


def vector_data(kind="visual"):
    return dict(
        **BASE,
        embedding_id=OTHER,
        embedding_type=kind,
        chunk_id=CHUNK,
        collection=f"{kind}-v1",
        point_id=OTHER,
        model="fixture-encoder",
        model_version="1",
        embedding_space="fixture-v1",
        dimensions=16,
        **({"caption_id": CAPTION} if kind == "caption" else {}),
    )


def indexed_data():
    frame = {
        key: BASE[key] for key in ("producer_version", "video_id", "camera_id", "index_revision_id")
    }
    return dict(
        **BASE,
        chunk_id=CHUNK,
        chunk_index=0,
        caption=caption_data(),
        keyframes=[
            dict(
                **frame,
                frame_id=FRAME,
                t=2,
                t_abs="2026-12-17T10:00:02+01:00",
                width=640,
                height=480,
            )
        ],
        vectors={"visual": vector_data(), "caption": vector_data("caption")},
    )


def test_active_and_static_index_representations_round_trip():
    active = IndexedChunk.model_validate(indexed_data())
    assert IndexedChunk.model_validate_json(active.model_dump_json()) == active
    data = indexed_data()
    data.update(caption=None, activity_status="static", caption_skip_reason="unchanged_scene")
    data["vectors"].pop("caption")
    assert IndexedChunk.model_validate(data).caption is None


@pytest.mark.parametrize(
    "change",
    [
        {"caption": None},
        {"activity_status": "uncertain", "caption": None},
        {"caption_skip_reason": "unchanged"},
        {"boundary_status": "provisional"},
    ],
)
def test_incomplete_active_representation_rejected(change):
    data = indexed_data()
    data.update(change)
    with pytest.raises(ValidationError):
        IndexedChunk.model_validate(data)


@pytest.mark.parametrize("target", ["caption", "frame", "vector"])
def test_cross_revision_outputs_rejected(target):
    data = indexed_data()
    child = {
        "caption": data["caption"],
        "frame": data["keyframes"][0],
        "vector": data["vectors"]["visual"],
    }[target]
    child["index_revision_id"] = OTHER
    with pytest.raises(ValidationError, match="share video"):
        IndexedChunk.model_validate(data)


def test_out_of_range_or_shifted_frames_rejected():
    for time, absolute in [(10, "2026-12-17T10:00:10+01:00"), (2, "2026-12-17T11:00:02+01:00")]:
        data = indexed_data()
        data["keyframes"][0].update(t=time, t_abs=absolute)
        with pytest.raises(ValidationError):
            IndexedChunk.model_validate(data)


def test_missing_caption_vector_and_unresolved_event_rejected():
    data = indexed_data()
    del data["vectors"]["caption"]
    with pytest.raises(ValidationError, match="vectors are missing"):
        IndexedChunk.model_validate(data)
    data = indexed_data()
    data["caption"]["supporting_event_ids"] = [OTHER]
    with pytest.raises(ValidationError, match="supporting events"):
        IndexedChunk.model_validate(data)


@pytest.mark.parametrize(
    "change",
    [
        {"generation_method": "reused"},
        {"reused_from_caption_id": OTHER},
        {"generation_method": "reused", "reused_from_caption_id": CAPTION},
        {"source_frame_ids": [FRAME, FRAME]},
        {"supporting_event_ids": [OTHER, OTHER]},
    ],
)
def test_caption_provenance_rejected(change):
    data = caption_data()
    data.update(change)
    with pytest.raises(ValidationError):
        Caption.model_validate(data)


def test_valid_reuse_and_empty_caption_request():
    data = caption_data()
    data.update(generation_method="reused", reused_from_caption_id=OTHER)
    assert Caption.model_validate(data).reused_from_caption_id == UUID(OTHER)
    with pytest.raises(ValidationError):
        CaptionRequest.model_validate(
            dict(**BASE, chunk_id=CHUNK, frame_ids=[], prompt_version="1")
        )


def test_summary_sources_and_vector_targets():
    data = dict(
        **BASE,
        level="TEN_MINUTES",
        child_chunk_ids=[CHUNK],
        caption_ids=[CAPTION],
        prompt_version="1",
        summary_id=OTHER,
        text="A person walked.",
        model="fixture-llm",
        model_version="1",
    )
    assert Summary.model_validate(data).summary_id == UUID(OTHER)
    invalid = deepcopy(data)
    invalid["caption_ids"] = []
    with pytest.raises(ValidationError, match="requires captions"):
        Summary.model_validate(invalid)
    data["child_summary_ids"] = [OTHER]
    with pytest.raises(ValidationError, match="cannot reference itself"):
        Summary.model_validate(data)
    vector = vector_data()
    vector.update(
        embedding_type="summary", chunk_id=None, summary_id=OTHER, child_chunk_ids=[CHUNK]
    )
    assert EmbeddingReference.model_validate(vector).summary_id == UUID(OTHER)
    vector["child_chunk_ids"] = []
    with pytest.raises(ValidationError, match="child chunks"):
        EmbeddingReference.model_validate(vector)


def test_summary_payload_and_chunk_payload_are_distinct():
    assert IndexPayload.model_validate(dict(**BASE, chunk_id=CHUNK)).chunk_id == CHUNK
    assert IndexPayload.model_validate(dict(**BASE, summary_id=OTHER, child_chunk_ids=[CHUNK]))
    with pytest.raises(ValidationError):
        IndexPayload.model_validate(
            dict(**BASE, summary_id=OTHER, chunk_id=CHUNK, child_chunk_ids=[CHUNK])
        )


def test_validation_success_requires_every_check_and_no_errors():
    checks = {name: True for name in IndexChecks.model_fields}
    data = dict(
        producer_version="fixture/1",
        video_id=VIDEO,
        index_revision_id=REVISION,
        valid=True,
        checks=checks,
    )
    assert IndexValidationResult.model_validate(data).valid
    for field in checks:
        changed = deepcopy(data)
        changed["checks"][field] = False
        with pytest.raises(ValidationError):
            IndexValidationResult.model_validate(changed)
    data["errors"] = ["Missing evidence"]
    with pytest.raises(ValidationError):
        IndexValidationResult.model_validate(data)


def test_schema_bundle_matches_models_and_wire_aliases():
    assert SCHEMA_PATH.read_text(encoding="utf-8") == schema_text()
    definitions = schema_bundle()["$defs"]
    assert "class" in definitions["Track"]["properties"]
    assert "object_class" not in definitions["Track"]["properties"]
    assert definitions["Caption"]["additionalProperties"] is False


@pytest.mark.parametrize(
    "event_start,event_end,track_start,track_end,accepted",
    [
        (5, None, 0, 20, True),
        (1, 5, 0, 20, False),
        (5, None, 6, 12, False),
        (15, None, 0, 20, False),
    ],
)
def test_event_overlap_uses_half_open_chunk_and_matching_track(
    event_start, event_end, track_start, track_end, accepted
):
    from datetime import datetime, timedelta

    origin = datetime.fromisoformat("2026-12-17T10:00:00+01:00")

    def absolute(seconds):
        return (origin + timedelta(seconds=seconds)).isoformat()

    data = indexed_data()
    for item in [data, data["caption"], *data["vectors"].values()]:
        item.update(t_start=5, t_end=15, t_start_abs=absolute(5), t_end_abs=absolute(15))
    data["keyframes"][0].update(t=7, t_abs=absolute(7))
    track = dict(BASE)
    track.update(
        track_id=57,
        **{"class": "person"},
        confidence=0.9,
        t_start=track_start,
        t_end=track_end,
        t_start_abs=absolute(track_start),
        t_end_abs=absolute(track_end),
    )
    event = {
        key: BASE[key] for key in ("producer_version", "video_id", "camera_id", "index_revision_id")
    }
    event.update(
        event_id=OTHER,
        event_type="ENTRY" if event_end is None else "DWELL",
        track_id=57,
        t=event_start,
        t_abs=absolute(event_start),
        confidence=0.9,
        chunk_ids=[CHUNK],
        configuration_id=OTHER,
        line_id=OTHER,
    )
    if event_end is not None:
        event.update(t_end=event_end, t_end_abs=absolute(event_end))
    data.update(tracks=[track], events=[event])
    if accepted:
        IndexedChunk.model_validate(data)
    else:
        with pytest.raises(ValidationError, match="event must overlap"):
            IndexedChunk.model_validate(data)


def static_summary_data():
    selection = {
        key: BASE[key] for key in ("producer_version", "video_id", "camera_id", "index_revision_id")
    }
    selection.update(
        chunk_id=CHUNK,
        activity_status="static",
        visual_frame_ids=[FRAME],
        caption_skip_reason="unchanged_scene",
    )
    return dict(
        **BASE,
        level="TEN_MINUTES",
        child_chunk_ids=[CHUNK],
        static_selections=[selection],
        prompt_version="1",
        summary_id=OTHER,
        text="No meaningful scene change was selected.",
        model="fixture-llm",
        model_version="1",
    )


def test_static_only_summary_preserves_explicit_selection_evidence():
    summary = Summary.model_validate(static_summary_data())
    assert not summary.caption_ids and not summary.event_ids
    assert Summary.model_validate_json(summary.model_dump_json()) == summary


@pytest.mark.parametrize(
    "change",
    [
        {"activity_status": "active"},
        {"visual_frame_ids": []},
        {"event_ids": [OTHER]},
        {"vlm_frame_ids": [FRAME]},
        {"reused_caption_id": OTHER},
        {"caption_skip_reason": None},
        {"index_revision_id": OTHER},
        {"camera_id": OTHER},
        {"chunk_id": f"{VIDEO}-000001"},
    ],
)
def test_static_only_summary_rejects_inconsistent_selections(change):
    data = static_summary_data()
    data["static_selections"][0].update(change)
    with pytest.raises(ValidationError):
        Summary.model_validate(data)


def test_static_summary_requires_exact_unique_child_coverage():
    data = static_summary_data()
    data["child_chunk_ids"].append(f"{VIDEO}-000001")
    with pytest.raises(ValidationError, match="cover exactly"):
        Summary.model_validate(data)
    data = static_summary_data()
    data["static_selections"] *= 2
    with pytest.raises(ValidationError, match="duplicate"):
        Summary.model_validate(data)
    data = static_summary_data()
    data["static_selections"] = []
    with pytest.raises(ValidationError, match="requires captions"):
        Summary.model_validate(data)


@pytest.mark.parametrize("field", ["caption_ids", "event_ids", "child_summary_ids"])
def test_static_only_summary_rejects_contradictory_evidence(field):
    data = static_summary_data()
    data[field] = [CAPTION]
    with pytest.raises(ValidationError, match="cannot coexist"):
        Summary.model_validate(data)
