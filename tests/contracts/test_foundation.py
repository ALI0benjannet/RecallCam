from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from recallcam_shared.contracts.common import StorageReference, TimeRange
from recallcam_shared.contracts.enums import Colour, ObjectClass
from recallcam_shared.contracts.evidence import ClipReference
from recallcam_shared.contracts.jobs import JobContext, QueueMessage, StageProgress
from recallcam_shared.contracts.perception import BoundingBox, Event, Track
from recallcam_shared.contracts.preparation import Chunk
from recallcam_shared.contracts.selection import FrameSelection

VIDEO = "11111111-1111-4111-8111-111111111111"
CAMERA = "22222222-2222-4222-8222-222222222222"
REVISION = "33333333-3333-4333-8333-333333333333"
FRAME = "44444444-4444-4444-8444-444444444444"
BASE = dict(
    producer_version="fixture/1.0", video_id=VIDEO, camera_id=CAMERA, index_revision_id=REVISION
)
RANGE = dict(
    t_start=0,
    t_end=10,
    t_start_abs="2026-12-17T10:00:00+01:00",
    t_end_abs="2026-12-17T10:00:10+01:00",
)


@pytest.mark.parametrize(
    "change",
    [
        dict(t_end=0),
        dict(t_end=float("nan")),
        dict(t_end_abs="2026-12-17T10:00:11+01:00"),
        dict(t_start_abs="2026-12-17T10:00:00"),
        dict(t_start_abs=1730000000),
        dict(t_end=0.0001, t_end_abs=RANGE["t_start_abs"]),
    ],
)
def test_invalid_timeline(change):
    with pytest.raises(ValidationError):
        TimeRange(**(RANGE | change))


def test_dst_range_uses_elapsed_time():
    zone = ZoneInfo("Europe/Paris")
    value = TimeRange(
        t_start=0,
        t_end=3600,
        t_start_abs=datetime(2026, 10, 25, 2, tzinfo=zone, fold=0),
        t_end_abs=datetime(2026, 10, 25, 2, tzinfo=zone, fold=1),
    )
    assert value.t_end == 3600


@pytest.mark.parametrize(
    "key",
    [
        "/Users/person/frame.jpg",
        r"C:\frames\a.jpg",
        "frames/../a.jpg",
        "https://host/a",
        "frames//a",
        "frame\x00.jpg",
    ],
)
def test_storage_rejects_machine_paths_and_traversal(key):
    with pytest.raises(ValidationError):
        StorageReference(bucket="recallcam", key=key)


def test_chunk_identity_and_duplicate_candidates():
    good = (
        BASE
        | RANGE
        | dict(
            chunk_id=f"{VIDEO}-000000",
            chunk_index=0,
            boundary_status="final",
            candidate_frame_ids=[FRAME],
        )
    )
    assert Chunk(**good).video_id == UUID(VIDEO)
    for change in [
        dict(chunk_index=1),
        dict(chunk_id=f"{CAMERA}-000000"),
        dict(candidate_frame_ids=[FRAME, FRAME]),
    ]:
        with pytest.raises(ValidationError):
            Chunk(**(good | change))


def test_strict_version_and_required_producer():
    good = dict(producer_version="test/1.0", job_id=VIDEO)
    assert QueueMessage(**good).schema_version == "1.0"
    for data in [dict(job_id=VIDEO), good | dict(schema_version="2.0"), good | dict(image="bytes")]:
        with pytest.raises(ValidationError):
            QueueMessage(**data)


def test_selection_preserves_static_visual_coverage():
    good = BASE | dict(
        chunk_id=f"{VIDEO}-000000",
        activity_status="static",
        visual_frame_ids=[FRAME],
        caption_skip_reason="unchanged_scene",
    )
    assert FrameSelection(**good).vlm_frame_ids == []
    for change in [
        dict(visual_frame_ids=[]),
        dict(caption_skip_reason=None),
        dict(activity_status="active"),
        dict(vlm_frame_ids=[FRAME]),
    ]:
        with pytest.raises(ValidationError):
            FrameSelection(**(good | change))


def test_event_needs_evidence_geometry_and_duration():
    good = BASE | dict(
        event_id=FRAME,
        event_type="ENTRY",
        track_id=57,
        t=3,
        t_abs=RANGE["t_start_abs"],
        confidence=0.9,
        chunk_ids=[f"{VIDEO}-000000"],
        configuration_id=FRAME,
        line_id=FRAME,
    )
    assert Event(**good).event_type == "ENTRY"
    for change in [
        dict(line_id=None),
        dict(confidence=1.1),
        dict(event_type="DWELL"),
        dict(chunk_ids=[f"{CAMERA}-000000"]),
    ]:
        with pytest.raises(ValidationError):
            Event(**(good | change))


def test_track_colours_association_and_json_alias():
    good = BASE | RANGE | dict(track_id=57, object_class="person", confidence=0.9)
    assert Track(**good).model_dump(mode="json")["class"] == "person"
    for attributes in [
        dict(upper_colour="black"),
        dict(carried=[dict(track_id=57, object_class="backpack", confidence=0.9)]),
    ]:
        with pytest.raises(ValidationError):
            Track(**(good | dict(attributes=attributes)))
    assert len(Colour) == 11
    assert ObjectClass.BACKPACK.value == "backpack"


def test_normalized_boxes():
    with pytest.raises(ValidationError):
        BoundingBox(x=0.9, y=0.1, width=0.2, height=0.2)


def test_progress_cannot_claim_unfinished_work():
    good = dict(
        producer_version="test/1.0",
        job_id=VIDEO,
        stage="captions",
        status="running",
        processed_units=1,
        total_units=2,
        unit="chunks",
        attempt=1,
    )
    assert StageProgress(**good).processed_units == 1
    for change in [dict(processed_units=3), dict(status="succeeded"), dict(attempt=0)]:
        with pytest.raises(ValidationError):
            StageProgress(**(good | change))


def test_clip_reference_requires_unique_chunks():
    with pytest.raises(ValidationError):
        ClipReference(
            producer_version="test/1.0",
            camera_id=CAMERA,
            t_start_abs=RANGE["t_start_abs"],
            t_end_abs=RANGE["t_end_abs"],
            chunk_ids=[f"{VIDEO}-000000"] * 2,
        )


def test_job_context_forbids_secret_or_inline_data():
    with pytest.raises(ValidationError):
        JobContext(
            **BASE,
            job_id=VIDEO,
            source=dict(bucket="recallcam", key="original.mp4"),
            config_revision="v1",
            camera_config_revision=FRAME,
            api_key="secret",
        )


def test_configuration_requires_model_provenance_and_embedding_spaces():
    from recallcam_shared.contracts.processing_config import ProcessingConfig

    model = dict(model_id="example", model_version="v1")
    embedding = model | dict(embedding_space="space-v1", dimensions=16)
    generation = model | dict(prompt_version="v1")
    good = dict(
        producer_version="test/1.0",
        config_revision="v1",
        selection_policy_version="v1",
        cv_model=model,
        tracker=model,
        visual_embedding_model=embedding,
        text_embedding_model=embedding,
        vlm_model=generation,
        llm_model=generation,
    )
    config = ProcessingConfig(**good)
    assert config.cv_fps == 5
    with pytest.raises(ValidationError):
        config.cv_fps = 7
    with pytest.raises(ValidationError):
        config.vlm_model.model_id = "other"
    for change in [
        dict(cv_fps=4),
        dict(chunk_overlap_seconds=10),
        dict(vlm_model=model),
        dict(text_embedding_model=model),
        dict(api_key="secret"),
    ]:
        with pytest.raises(ValidationError):
            ProcessingConfig(**(good | change))


def test_camera_geometry_rejects_duplicate_and_degenerate_shapes():
    from recallcam_shared.contracts.perception import CameraConfiguration

    line = dict(
        line_id=FRAME,
        name="door",
        start=dict(x=0.1, y=0.1),
        end=dict(x=0.8, y=0.1),
        entry_direction="negative_to_positive",
    )
    config = dict(
        producer_version="test/1.0",
        camera_id=CAMERA,
        configuration_id=REVISION,
        version=1,
        reference_frame_id=FRAME,
        lines=[line],
    )
    assert CameraConfiguration(**config).version == 1
    for change in [
        dict(lines=[line, line]),
        dict(lines=[line | dict(end=line["start"])]),
        dict(
            zones=[
                dict(
                    zone_id=FRAME,
                    name="room",
                    polygon=[dict(x=0.1, y=0.1), dict(x=0.2, y=0.2), dict(x=0.3, y=0.3)],
                )
            ]
        ),
    ]:
        with pytest.raises(ValidationError):
            CameraConfiguration(**(config | change))
